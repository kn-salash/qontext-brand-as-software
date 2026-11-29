import json

import app.main as m


def test_tavily_disabled_without_key(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    assert m.research_company_with_tavily("https://linear.app") is None


def test_tavily_parses_results(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "test-key")

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"answer": "Linear builds issue tracking.", "results": [
                {"title": "Linear", "url": "https://linear.app", "content": "Purpose-built tool for planning."}]}).encode()

    seen = {}

    def fake_urlopen(req, timeout=0):
        seen["auth"] = req.headers.get("Authorization")
        seen["body"] = json.loads(req.data)
        return FakeResp()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    out = m.research_company_with_tavily("https://www.linear.app/")
    assert out["provider"] == "tavily" and out["sources"][0]["url"] == "https://linear.app"
    assert seen["auth"] == "Bearer test-key" and "linear.app" in seen["body"]["query"]


def test_tavily_failure_returns_none(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "test-key")

    def boom(*a, **k):
        raise OSError("network down")

    monkeypatch.setattr("urllib.request.urlopen", boom)
    assert m.research_company_with_tavily("https://linear.app") is None
