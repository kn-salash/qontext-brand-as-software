from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.main import app


@pytest.fixture(autouse=True)
def isolated_state_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    test_state_file = tmp_path / "brand_state.json"
    monkeypatch.setattr(main_module, "STATE_DIR", tmp_path)
    monkeypatch.setattr(main_module, "STATE_FILE", test_state_file)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    return test_state_file


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


def test_healthz(client: TestClient) -> None:
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}


def test_index_serves_brand_home_ui(client: TestClient) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers.get("content-type", "")
    assert "Qontext" in resp.text
    assert "Logos, Lockups &amp; Mark Guidance" in resp.text
    assert "Exemplary Work &amp; Reference Patterns" in resp.text


def test_get_brand_initializes_all_brand_home_sections_with_guidance(client: TestClient) -> None:
    resp = client.get("/api/brand")
    assert resp.status_code == 200
    payload = resp.json()
    brand = payload["brand"]
    assert brand["company_name"] == "Qontext"
    for section in ("logos", "colors", "typography", "voice", "examples", "rules"):
        assert section in brand
        assert len(brand[section]) >= 1
        for item in brand[section]:
            assert item.get("agent_guidance"), f"Missing agent_guidance in {section} item {item}"


def test_presets_list_and_load(client: TestClient) -> None:
    resp = client.get("/api/presets")
    assert resp.status_code == 200
    presets = resp.json()["presets"]
    preset_ids = [p["id"] for p in presets]
    assert "qontext-ai" in preset_ids
    assert "linear-app" in preset_ids
    assert "stripe-com" in preset_ids

    load_resp = client.post("/api/presets/linear-app/load")
    assert load_resp.status_code == 200
    loaded_brand = load_resp.json()["brand"]
    assert loaded_brand["company_name"] == "Linear"
    assert len(loaded_brand["logos"]) >= 1
    assert len(loaded_brand["examples"]) >= 1

    not_found = client.post("/api/presets/nonexistent-id/load")
    assert not_found.status_code == 404


def test_update_brand_meta_and_reset(client: TestClient) -> None:
    resp = client.put(
        "/api/brand/meta",
        json={
            "company_name": "Qontext Studio",
            "url": "qontext.studio",
            "tagline": "Living brand infrastructure",
            "summary": "Swiss editorial precision.",
        },
    )
    assert resp.status_code == 200
    updated = resp.json()["brand"]
    assert updated["company_name"] == "Qontext Studio"
    assert updated["url"] == "https://qontext.studio"
    assert updated["tagline"] == "Living brand infrastructure"

    reset_resp = client.post("/api/brand/reset")
    assert reset_resp.status_code == 200
    assert reset_resp.json()["brand"]["company_name"] == "Qontext"


def test_crud_across_all_brand_home_sections(client: TestClient) -> None:
    # 1. Add a logo
    add_logo = client.post(
        "/api/brand/logos",
        json={
            "name": "Monochrome Stamp",
            "variant": "Badge Lockup",
            "background": "#0B0C0E",
            "clearspace": "12px clearspace",
            "usage": "Footer stamp",
            "agent_guidance": "Render at 24px square on dark surfaces only.",
        },
    )
    assert add_logo.status_code == 200
    logo_item = add_logo.json()["item"]
    assert logo_item["name"] == "Monochrome Stamp"
    assert logo_item["agent_guidance"] == "Render at 24px square on dark surfaces only."

    # 2. Add a colour
    add_color = client.post(
        "/api/brand/colors",
        json={
            "name": "Cobalt Pulse",
            "hex": "2563eb",
            "role": "Interactive Focus",
            "usage": "Focus rings and links",
            "agent_guidance": "Use for 2px focus rings.",
        },
    )
    assert add_color.status_code == 200
    color_item = add_color.json()["item"]
    assert color_item["hex"] == "#2563EB"

    # 3. Update the colour and its agent_guidance
    patch_color = client.patch(
        f"/api/brand/colors/{color_item['id']}",
        json={
            "name": "Cobalt Signal",
            "hex": "#1D4ED8",
            "agent_guidance": "Bind to --brand-focus-ring with 2px offset.",
            "status": "accepted",
        },
    )
    assert patch_color.status_code == 200
    assert patch_color.json()["item"]["hex"] == "#1D4ED8"
    assert patch_color.json()["item"]["agent_guidance"] == "Bind to --brand-focus-ring with 2px offset."

    # 4. Add an example
    add_example = client.post(
        "/api/brand/examples",
        json={
            "title": "API Reference Banner",
            "category": "Documentation UI",
            "description": "Monospace header block",
            "snippet": "<code>GET /api/brand</code>",
            "agent_guidance": "Always show HTTP verb in uppercase JetBrains Mono.",
        },
    )
    assert add_example.status_code == 200
    ex_id = add_example.json()["item"]["id"]

    # 5. Delete the example
    del_resp = client.delete(f"/api/brand/examples/{ex_id}")
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted"] == ex_id


def test_onboard_url_heuristic_fallback(client: TestClient) -> None:
    resp = client.post(
        "/api/onboard/url",
        json={"url": "acme-design.io", "notes": "Minimal industrial aesthetic", "fetch_live": False},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["source"] == "heuristic"
    brand = data["brand"]
    assert brand["url"] == "https://acme-design.io"
    for sec in ("logos", "colors", "typography", "voice", "examples", "rules"):
        assert len(brand[sec]) >= 1
        for item in brand[sec]:
            assert item["agent_guidance"]


def test_onboard_url_with_mocked_gemini(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-fake-gemini-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")

    mock_gemini_brand = {
        "company_name": "Veloce AI",
        "tagline": "Autonomous design engineering.",
        "summary": "Crisp monochrome grid with kinetic emerald highlights.",
        "logos": [
            {
                "name": "Veloce Vector Crest",
                "variant": "Primary Mark",
                "background": "#F8FAFC",
                "clearspace": "16px clearspace",
                "usage": "Top nav",
                "agent_guidance": "Keep 16px clearspace on #F8FAFC surfaces.",
            }
        ],
        "colors": [
            {
                "name": "Veloce Ink",
                "hex": "#0F172A",
                "role": "Primary Ink",
                "usage": "Headings",
                "agent_guidance": "Use for all H1/H2 text.",
                "confidence": 0.98,
            }
        ],
        "typography": [
            {
                "role": "Display",
                "family": "Space Grotesk",
                "fallback": "sans-serif",
                "weight": "600",
                "scale": "3rem / 1.1",
                "usage": "Headlines",
                "agent_guidance": "Set in sentence case with -0.02em tracking.",
            }
        ],
        "voice": [
            {
                "pillar": "Zero Latency Prose",
                "description": "Direct technical statements.",
                "example": "Deploy verified interfaces in 50ms.",
                "agent_guidance": "Keep sentences under 16 words.",
            }
        ],
        "examples": [
            {
                "title": "Veloce Hero Block",
                "category": "Landing UI",
                "description": "High contrast hero",
                "snippet": "<header>Veloce</header>",
                "agent_guidance": "Pair Space Grotesk H1 with monospace eyebrow.",
            }
        ],
        "rules": [
            {
                "category": "Typography",
                "do": "Use Space Grotesk for display.",
                "dont": "Never use decorative script fonts.",
                "agent_guidance": "Validate font-family against approved tokens.",
            }
        ],
    }

    class DummyResponse:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {
                "candidates": [
                    {"content": {"parts": [{"text": json.dumps(mock_gemini_brand)}]}}
                ]
            }

    original_post = main_module.httpx.Client.post

    def mock_post(self: Any, url: str, **kwargs: Any) -> Any:
        if "generativelanguage.googleapis.com" in str(url):
            assert "generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent" in str(url)
            assert kwargs["headers"]["x-goog-api-key"] == "test-fake-gemini-key"
            return DummyResponse()
        return original_post(self, url, **kwargs)

    monkeypatch.setattr(main_module.httpx.Client, "post", mock_post)

    resp = client.post(
        "/api/onboard/url",
        json={"url": "https://veloce.ai", "fetch_live": False},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["source"] == "gemini"
    assert data["brand"]["company_name"] == "Veloce AI"
    assert data["brand"]["logos"][0]["name"] == "Veloce Vector Crest"
    assert data["brand"]["examples"][0]["title"] == "Veloce Hero Block"


def test_enhance_guidance_endpoint_heuristic_and_mocked_gemini(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Heuristic mode (no GEMINI_API_KEY)
    resp = client.post(
        "/api/brand/guidance/enhance",
        json={"section": "colors", "item_id": "col-1", "context": "Enforce AAA contrast"},
    )
    assert resp.status_code == 200
    assert resp.json()["source"] == "heuristic"
    assert "Enforce AAA contrast" in resp.json()["agent_guidance"]

    # Mocked Gemini mode
    monkeypatch.setenv("GEMINI_API_KEY", "test-fake-gemini-key")

    class DummyGuidanceResponse:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {
                                            "agent_guidance": "Bind Obsidian Ink (#0B0C0E) to --brand-ink and enforce >= 14:1 contrast."
                                        }
                                    )
                                }
                            ]
                        }
                    }
                ]
            }

    original_post = main_module.httpx.Client.post

    def mock_guidance_post(self: Any, url: str, **kw: Any) -> Any:
        if "generativelanguage.googleapis.com" in str(url):
            return DummyGuidanceResponse()
        return original_post(self, url, **kw)

    monkeypatch.setattr(main_module.httpx.Client, "post", mock_guidance_post)

    resp_gemini = client.post(
        "/api/brand/guidance/enhance",
        json={"section": "colors", "item_id": "col-1"},
    )
    assert resp_gemini.status_code == 200
    assert resp_gemini.json()["source"] == "gemini"
    assert "--brand-ink" in resp_gemini.json()["agent_guidance"]


def test_accept_all_and_export_brand_context(client: TestClient) -> None:
    accept_resp = client.post("/api/brand/accept-all", json={})
    assert accept_resp.status_code == 200

    export_resp = client.get("/api/brand/export")
    assert export_resp.status_code == 200
    data = export_resp.json()
    assert "--brand-obsidian-ink: #0B0C0E;" in data["css_variables"]
    assert "## 1. Logo System & Mark Guidance" in data["agent_markdown"]
    assert "## 5. Exemplary Work & Reference Snippets" in data["agent_markdown"]
    assert "Agent Guidance" in data["agent_markdown"]
    mcp_system = data["mcp_resource"]["system"]
    for sec in ("logos", "colors", "typography", "voice", "examples", "rules"):
        assert len(mcp_system[sec]) >= 1
