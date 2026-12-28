import pytest


@pytest.fixture(autouse=True)
def local_test_hosts(monkeypatch):
    # TestClient's synthetic host is explicitly enabled only in tests.
    monkeypatch.setenv("AI_WORKBENCH_ALLOWED_HOSTS", "localhost,127.0.0.1,::1,testserver,test")


@pytest.fixture(autouse=True)
def no_repair_agent(monkeypatch):
    # It starts real containers. The tests that need it switch it on.
    monkeypatch.setenv("AI_WORKBENCH_REPAIR_AGENT", "off")
