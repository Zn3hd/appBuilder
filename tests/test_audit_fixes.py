"""Regression tests for the availability, origin, timeout and PDF audit findings."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import logging
import json
import threading
from time import monotonic
from types import SimpleNamespace
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient

from helpers import wait_for_run
from test_execution_controls import REQUIREMENTS, roles
from test_release_gates import Agent
from workbench import ai_providers, extract_document, generation
from workbench.ai import AIServiceUnavailableError
from workbench.ai_providers import LangChainAIClient
from workbench.generation import GenerationError, GenerationService
from workbench.jobs import DataDirectoryLock, JobQueue
from workbench.main import create_app
from workbench.settings import model_timeout


@pytest.fixture(autouse=True)
def ready_test_provider(monkeypatch):
    monkeypatch.setattr('workbench.main.provider_status', lambda *args: SimpleNamespace(available=True))


def submit(client, **kwargs):
    return client.post('/api/generation/runs',
                       data={'ai_provider': 'ollama', 'ai_model': 'test-model'},
                       files={'requirements': ('requirements.md', REQUIREMENTS)}, **kwargs)


def test_many_queued_jobs_do_not_block_health_or_cancellation(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    class SlowAgent(Agent):
        def generate_json(self, *args):
            entered.set()
            assert release.wait(30)
            return super().generate_json(*args)

    monkeypatch.setattr('workbench.main.provider_status', lambda *args: SimpleNamespace(available=True))
    app = create_app(tmp_path, ai_client=SlowAgent())
    with TestClient(app) as client:
        try:
            # More than AnyIO's default 40 request-worker tokens.
            run_ids = [submit(client).json()['id'] for _ in range(45)]
            assert entered.wait(2)
            with ThreadPoolExecutor(max_workers=1) as pool:
                response = pool.submit(client.get, '/api/health').result(timeout=2)
                assert response.status_code == 200
                response = pool.submit(client.post, f'/api/generation/runs/{run_ids[0]}/cancel').result(timeout=2)
                assert response.json()['status'] == 'cancelled'
            for run_id in run_ids[1:]:
                assert client.post(f'/api/generation/runs/{run_id}/cancel').status_code == 200
        finally:
            release.set()


def test_slow_upload_extraction_does_not_block_health_and_decodes_once(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    calls = []

    def decode(*args):
        calls.append(True)
        entered.set()
        assert release.wait(5)
        return REQUIREMENTS.decode()

    monkeypatch.setattr(generation, '_decode_requirement', decode)
    monkeypatch.setattr('workbench.main.provider_status', lambda *args: SimpleNamespace(available=True))
    app = create_app(tmp_path, ai_client=Agent())

    async def exercise():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver') as client:
                upload = asyncio.create_task(submit(client))
                try:
                    # A blocking extraction must not prevent timers or health requests.
                    deadline = monotonic() + 3
                    while not entered.is_set() and monotonic() < deadline:
                        await asyncio.sleep(.01)
                    assert entered.is_set()
                    response = await asyncio.wait_for(client.get('/api/health'), 1)
                    assert response.status_code == 200
                    assert not upload.done()
                finally:
                    release.set()
                    response = await upload
                assert response.status_code == 202

    asyncio.run(exercise())
    assert len(calls) == 1


@pytest.mark.parametrize('headers', [
    {'Origin': 'https://untrusted.example'}, {'Origin': 'null'},
    {'Origin': 'http://testserver:9999'}, {'Origin': 'http://testserver.attacker.example'},
    {'Sec-Fetch-Site': 'cross-site'}, {'Origin': 'http://testserver', 'Sec-Fetch-Site': 'cross-site'},
])
def test_cross_origin_writes_are_rejected_before_model_or_upload_processing(tmp_path, headers):
    with TestClient(create_app(tmp_path, ai_client=Agent())) as client:
        response = submit(client, headers=headers)
        assert response.status_code == 403
        assert not list((tmp_path / 'generations').glob('*/run.json'))
        assert client.post('/api/workspaces', headers=headers, json={}).status_code == 403
        assert client.delete('/api/generation/runs', headers=headers).status_code == 403


@pytest.mark.parametrize('headers', [{}, {'Origin': 'http://testserver'}, {'Origin': 'http://testserver:80', 'Sec-Fetch-Site': 'same-origin'}])
def test_same_origin_and_originless_cli_requests_work(tmp_path, headers):
    with TestClient(create_app(tmp_path, ai_client=Agent())) as client:
        response = submit(client, headers=headers)
        assert response.status_code == 202
        assert wait_for_run(client, response.json()['id']).json()['status'] == 'awaiting_approval'


def test_only_explicit_local_hosts_are_allowed(tmp_path, monkeypatch):
    monkeypatch.delenv('AI_WORKBENCH_ALLOWED_HOSTS')
    app = create_app(tmp_path, ai_client=Agent())
    with TestClient(app, base_url='http://localhost:8765') as client:
        assert client.get('/api/health').status_code == 200
        assert client.get('/api/health', headers={'Host': 'attacker.example'}).status_code == 400
        assert client.get('/api/health', headers={'Host': '127.0.0.1.attacker.example'}).status_code == 400
        assert client.get('/api/health', headers={'Host': '[::1]:8765'}).status_code == 200
        assert submit(client, headers={'Origin': 'http://localhost:8765'}).status_code == 202


@pytest.mark.parametrize('value', ['0', '-1', 'nan', 'inf', '', 'invalid'])
def test_model_timeout_rejects_invalid_values(monkeypatch, value):
    monkeypatch.setenv('AI_WORKBENCH_TIMEOUT_SECONDS', value)
    with pytest.raises(ValueError, match='finite positive'):
        model_timeout()


def test_timeout_fails_run_settles_budget_and_dispatches_next_job(tmp_path):
    class TimeoutOnce:
        calls = 0

        def invoke(self, messages):
            self.calls += 1
            if self.calls == 1:
                raise TimeoutError('private provider data')
            return SimpleNamespace(content=json.dumps(Agent().generate_json(*[m[1] for m in messages])))

    model = TimeoutOnce()
    client = LangChainAIClient('groq', 'test-model', model)
    service = GenerationService(tmp_path, client, logging.getLogger('test-timeout'))
    queue = JobQueue(service)
    ids = [service.create_run([('requirements.md', REQUIREMENTS)], None, 'Local Python', role_settings=roles()) for _ in range(2)]
    for run_id in ids:
        queue.enqueue(run_id, 'analyze')
    queue.run_pending()
    assert service.get_run(ids[0])['status'] == 'failed'
    assert 'timed out' in service.get_run(ids[0])['error']
    assert service.get_run(ids[1])['status'] == 'awaiting_approval'
    assert model.calls == 2
    assert service.budgets.totals()['ollama']['reserved_tokens'] == 0


def test_openrouter_disables_sdk_retries():
    class Model:
        def invoke(self, messages, **kwargs):
            assert kwargs == {'retries': None}
            return SimpleNamespace(content='{"ok": true}')

    assert LangChainAIClient('openrouter', 'test', Model()).generate_json('system', 'user') == {'ok': True}


def test_mixed_pdf_preserves_page_order_and_ocrs_only_scanned_pages(monkeypatch):
    pages = [SimpleNamespace(extract_text=lambda: 'First readable requirement'),
             SimpleNamespace(extract_text=lambda: ''),
             SimpleNamespace(extract_text=lambda: 'Third readable requirement')]
    monkeypatch.setattr(generation, 'PdfReader', lambda *args, **kwargs: SimpleNamespace(pages=pages))
    rendered = []

    class Page:
        def get_pixmap(self, **kwargs):
            rendered.append(True)
            return SimpleNamespace(width=2, height=2, samples=b'\0' * 12)

    # Special methods must be present on the type, not the instance.
    document = type('Document', (), {'__iter__': lambda self: iter([Page(), Page(), Page()]), 'close': lambda self: None})()
    monkeypatch.setattr(generation, 'fitz', SimpleNamespace(open=lambda **kwargs: document))
    monkeypatch.setattr(generation, 'Image', SimpleNamespace(frombytes=lambda *args: object()))
    def ocr(image, **kwargs):
        assert 0 < kwargs['timeout'] <= 30
        return 'Second scanned requirement'
    monkeypatch.setattr(generation, 'pytesseract', SimpleNamespace(image_to_string=ocr))
    text = generation._decode_requirement('mixed.pdf', b'%PDF')
    assert text.split('\n\n') == ['First readable requirement', 'Second scanned requirement', 'Third readable requirement']
    assert len(rendered) == 1
    monkeypatch.setattr(generation, 'pytesseract', None)
    with pytest.raises(GenerationError, match='require OCR support'):
        generation._decode_requirement('mixed.pdf', b'%PDF')


def test_ocr_rejects_oversized_page_before_rendering(monkeypatch):
    page = SimpleNamespace(rect=SimpleNamespace(width=100000, height=100000))
    document = type('Document', (), {'__iter__': lambda self: iter([page]), 'close': lambda self: None})()
    monkeypatch.setattr(generation, 'fitz', SimpleNamespace(open=lambda **kwargs: document))
    with pytest.raises(GenerationError, match='rendering limit'):
        generation._ocr_pdf_text('large.pdf', b'%PDF', [''])


def test_real_docx_worker_extracts_once_without_persisting_upload(tmp_path):
    data = BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Document requirement</w:t></w:r></w:p></w:body></w:document>')
    assert extract_document.extract_requirement('requirements.docx', data.getvalue()) == 'Document requirement'


def test_real_document_worker_is_terminated_at_deadline(monkeypatch):
    monkeypatch.setenv('AI_WORKBENCH_EXTRACTION_TIMEOUT_SECONDS', '.001')
    started = monotonic()
    with pytest.raises(GenerationError, match='extraction exceeded'):
        extract_document.extract_requirement('requirements.pdf', b'%PDF')
    assert monotonic() - started < 5


def test_shutdown_keeps_directory_lock_until_active_model_returns(tmp_path):
    entered, release = threading.Event(), threading.Event()

    class BlockingAgent(Agent):
        def generate_json(self, *args):
            entered.set()
            assert release.wait(5)
            return super().generate_json(*args)

    app = create_app(tmp_path, ai_client=BlockingAgent())

    async def exercise():
        lifespan = app.router.lifespan_context(app)
        await lifespan.__aenter__()
        service, queue = app.state.generation_service, app.state.job_queue
        run_id = service.create_run([('requirements.md', REQUIREMENTS)], None, 'Local Python', role_settings=roles())
        queue.enqueue(run_id, 'analyze')
        queue.notify()
        deadline = monotonic() + 2
        while not entered.is_set() and monotonic() < deadline:
            await asyncio.sleep(.01)
        assert entered.is_set()
        shutdown = asyncio.create_task(lifespan.__aexit__(None, None, None))
        contender = DataDirectoryLock(service.root)
        try:
            await asyncio.sleep(.05)
            assert not shutdown.done()
            with pytest.raises(RuntimeError, match='single API worker'):
                contender.acquire()
        finally:
            release.set()
            await asyncio.wait_for(shutdown, 3)
        contender.acquire()
        contender.release()
        assert service.get_run(run_id)['status'] == 'interrupted'
        assert not list((service.root / run_id).glob('checkpoints/*.json'))

    asyncio.run(exercise())


def test_real_pdf_worker_extracts_readable_pdf():
    fitz = pytest.importorskip('pymupdf')
    document = fitz.open()
    try:
        document.new_page().insert_text((72, 72), 'Preserve this readable requirement')
        assert 'Preserve this readable requirement' in extract_document.extract_requirement('requirements.pdf', document.tobytes())
    finally:
        document.close()


@pytest.mark.parametrize('provider,module', [
    ('ollama', 'langchain_ollama'), ('gemini', 'langchain_google_genai'),
    ('groq', 'langchain_groq'), ('openrouter', 'langchain_openrouter'),
    ('cloudflare', 'langchain_openai'),
])
def test_installed_provider_adapters_accept_timeout_configuration(monkeypatch, provider, module):
    # Optional integration validation without sending any model requests.
    pytest.importorskip(module)
    for key in ('GOOGLE_API_KEY', 'GROQ_API_KEY', 'OPENROUTER_API_KEY', 'CLOUDFLARE_API_TOKEN', 'CLOUDFLARE_ACCOUNT_ID'):
        monkeypatch.setenv(key, 'test-placeholder-not-a-real-key')
    monkeypatch.setenv('AI_WORKBENCH_TIMEOUT_SECONDS', '7.5')
    monkeypatch.setattr(ai_providers, 'provider_status', lambda *args: SimpleNamespace(available=True))
    model = ai_providers.create_provider_client(provider, 'test-model').chat_model
    if provider == 'ollama':
        assert model._client._client.timeout.read == 7.5
    elif provider == 'gemini':
        assert model.timeout == 7.5
        assert model.max_retries == 1
    else:
        assert model.request_timeout == (7500 if provider == 'openrouter' else 7.5)
        assert model.max_retries == 0
