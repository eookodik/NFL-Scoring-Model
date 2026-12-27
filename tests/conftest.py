import pytest

from scripts import live_inputs


@pytest.fixture(autouse=True)
def forbid_external_http(monkeypatch):
    def unexpected_http(*args, **kwargs):
        pytest.fail("Tests must mock external HTTP requests")

    monkeypatch.setattr(live_inputs, "urlopen", unexpected_http)
