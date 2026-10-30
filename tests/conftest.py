import pytest


@pytest.fixture(autouse=True)
def local_test_hosts(monkeypatch):
    # TestClient's synthetic host is explicitly enabled only in tests.
    monkeypatch.setenv("AI_WORKBENCH_ALLOWED_HOSTS", "localhost,127.0.0.1,::1,testserver,test")
