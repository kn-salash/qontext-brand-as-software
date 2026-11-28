from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import threading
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
    assert "followUpContainer" in resp.text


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

    invalid_url = client.put("/api/brand/meta", json={"url": "not_a_valid_domain"})
    assert invalid_url.status_code == 422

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

    # 4. Add typography, voice, example, rule
    add_typo = client.post(
        "/api/brand/typography",
        json={"role": "Caption", "family": "Inter", "weight": "400", "scale": "0.75rem / 1.4"},
    )
    assert add_typo.status_code == 200

    add_voice = client.post(
        "/api/brand/voice",
        json={"pillar": "Zero Fluff", "description": "Direct statements", "example": "Ship now."},
    )
    assert add_voice.status_code == 200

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

    add_rule = client.post(
        "/api/brand/rules",
        json={"category": "Accessibility", "do": "Maintain AA contrast", "dont": "Never use low-contrast grey"},
    )
    assert add_rule.status_code == 200

    # 5. Delete the example
    del_resp = client.delete(f"/api/brand/examples/{ex_id}")
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted"] == ex_id


def test_onboard_url_stages_proposals_and_preserves_accepted_brand_items(client: TestClient) -> None:
    """
    Verify QONTEXT-5: Onboarding must stage proposals as 'proposed', never overwrite accepted items,
    and ask 2-3 follow-up questions when signals are weak.
    """
    initial_brand = client.get("/api/brand").json()["brand"]
    initial_company = initial_brand["company_name"]
    initial_accepted_by_sec = {
        sec: [item["id"] for item in initial_brand[sec] if item["status"] == "accepted"]
        for sec in ("logos", "colors", "typography", "voice", "examples", "rules")
    }
    total_initial_accepted = sum(len(ids) for ids in initial_accepted_by_sec.values())
    assert total_initial_accepted > 0

    # Onboard a new URL with weak signals (fetch_live=False -> no HTML tokens)
    resp = client.post(
        "/api/onboard/url",
        json={"url": "acme-design.io", "notes": "Minimal industrial aesthetic", "fetch_live": False},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["source"] == "heuristic"
    assert data["signal_strength"] == "weak"
    assert 2 <= len(data["follow_up_questions"]) <= 3
    assert data["merge_counts"]["kept_accepted"] == total_initial_accepted
    assert data["merge_counts"]["staged_proposed"] > 0

    brand = data["brand"]
    # Curated company identity is preserved when accepted items exist
    assert brand["company_name"] == initial_company
    assert brand["staged_proposal_meta"]["url"] == "https://acme-design.io"

    for sec in ("logos", "colors", "typography", "voice", "examples", "rules"):
        items = brand[sec]
        current_accepted_ids = [item["id"] for item in items if item["status"] == "accepted"]
        proposed_items = [item for item in items if item["status"] == "proposed"]
        # Every previously accepted item is still present and accepted
        assert current_accepted_ids == initial_accepted_by_sec[sec]
        # New onboarding items are staged as 'proposed'
        assert len(proposed_items) >= 1
        for item in items:
            assert item["agent_guidance"]


def test_onboard_preserves_accepted_stripe_brand_on_re_onboard(client: TestClient) -> None:
    """
    Specifically test when Stripe is the live accepted brand: running onboarding for another URL
    must keep all accepted Stripe items and stage new ones as 'proposed'.
    """
    client.post("/api/presets/stripe-com/load")
    client.post("/api/brand/accept-all", json={})

    stripe_state = client.get("/api/brand").json()["brand"]
    assert stripe_state["company_name"] == "Stripe"
    stripe_accepted_colors = {c["hex"] for c in stripe_state["colors"] if c["status"] == "accepted"}
    assert "#635BFF" in stripe_accepted_colors

    # Run onboarding for a different URL
    onboard_resp = client.post(
        "/api/onboard/url",
        json={"url": "https://new-startup.io", "fetch_live": False},
    )
    assert onboard_resp.status_code == 200
    merged_brand = onboard_resp.json()["brand"]

    # Stripe identity and accepted items remain intact
    assert merged_brand["company_name"] == "Stripe"
    after_accepted_colors = {c["hex"] for c in merged_brand["colors"] if c["status"] == "accepted"}
    assert stripe_accepted_colors.issubset(after_accepted_colors)

    # Proposed items from new-startup.io are staged alongside accepted Stripe items
    proposed_colors = [c for c in merged_brand["colors"] if c["status"] == "proposed"]
    assert len(proposed_colors) >= 1


def test_onboard_strong_signals_vs_weak_signals_followup_questions(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    rich_html = """
    <html>
      <head>
        <title>Kinetix Systems — Precision Robotics</title>
        <meta name="description" content="Deterministic motion control infrastructure for industrial teams." />
        <meta name="theme-color" content="#FF4F1F" />
        <link href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@600&family=Inter:wght@400" rel="stylesheet" />
        <style>
          body { font-family: 'Space Grotesk', sans-serif; color: #0B0C0E; background: #F7F5F0; border-color: #10B981; }
        </style>
      </head>
      <body>
        <h1>Deterministic robotics control at microsecond scale</h1>
      </body>
    </html>
    """

    class DummyHtmlResp:
        status_code = 200
        text = rich_html

    monkeypatch.setattr(
        main_module.socket,
        "getaddrinfo",
        lambda host, port, proto=0: [(main_module.socket.AF_INET, main_module.socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))],
    )
    monkeypatch.setattr(main_module.httpx.Client, "get", lambda self, url, **kw: DummyHtmlResp())

    strong_resp = client.post(
        "/api/onboard/url",
        json={"url": "https://kinetix.dev", "fetch_live": True},
    )
    assert strong_resp.status_code == 200
    strong_data = strong_resp.json()
    assert strong_data["signal_strength"] == "strong"
    assert strong_data["follow_up_questions"] == []

    # Now test answering follow-up questions via /api/onboard/followup after a weak-signal run
    weak_resp = client.post(
        "/api/onboard/url",
        json={"url": "https://sparse-site.io", "fetch_live": False},
    )
    assert weak_resp.status_code == 200
    questions = weak_resp.json()["follow_up_questions"]
    assert 2 <= len(questions) <= 3

    followup_resp = client.post(
        "/api/onboard/followup",
        json={
            "answers": {
                questions[0]["id"]: "Use #10B981 emerald accent on #0B0C0E dark canvas",
                questions[1]["id"]: "Space Grotesk display with JetBrains Mono specs",
            }
        },
    )
    assert followup_resp.status_code == 200
    followup_data = followup_resp.json()
    assert followup_data["signal_strength"] == "refined"
    assert followup_data["follow_up_questions"] == []
    # Check that accepted items were still preserved and new hex from answer was incorporated in proposals
    proposed_hexes = {c["hex"] for c in followup_data["brand"]["colors"] if c["status"] == "proposed"}
    assert "#10B981" in proposed_hexes

    # Empty follow-up answers returns 422
    empty_followup = client.post("/api/onboard/followup", json={"answers": {}})
    assert empty_followup.status_code == 422


def test_onboard_url_with_mocked_gemini(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-fake-gemini-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")

    mock_gemini_brand = {
        "company_name": "Veloce AI",
        "tagline": "Autonomous design engineering.",
        "summary": "Crisp monochrome grid with kinetic emerald highlights.",
        "follow_up_questions": [
            {
                "id": "q1",
                "topic": "Dark Mode Polarity",
                "question": "Should dark mode be the default surface across marketing and docs?",
            },
            {
                "id": "q2",
                "topic": "Code Block Style",
                "question": "Which monospace font should agents bind to terminal specimens?",
            },
        ],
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
    assert data["proposal"]["company_name"] == "Veloce AI"
    assert len(data["follow_up_questions"]) == 2

    # Accepted seed items are kept AND Veloce AI items are staged as proposed
    brand = data["brand"]
    proposed_logo_names = [l["name"] for l in brand["logos"] if l["status"] == "proposed"]
    accepted_logo_names = [l["name"] for l in brand["logos"] if l["status"] == "accepted"]
    assert "Veloce Vector Crest" in proposed_logo_names
    assert "Primary Geometric Glyph" in accepted_logo_names

    proposed_example_titles = [e["title"] for e in brand["examples"] if e["status"] == "proposed"]
    assert "Veloce Hero Block" in proposed_example_titles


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


@pytest.mark.parametrize(
    "blocked_url",
    [
        "http://127.0.0.1:3101/",
        "https://127.0.0.1/",
        "http://localhost:8000/",
        "localhost",
        "http://sub.localhost/admin",
        "http://10.0.0.1/",
        "http://10.255.255.1:8080/internal",
        "http://169.254.169.254/latest/meta-data/",
        "http://192.168.1.1/",
        "http://172.16.0.1/",
        "http://0.0.0.0/",
        "http://[::1]:3101/",
        "http://240.0.0.1/",
        "file:///etc/passwd",
        "ftp://ftp.example.com/file",
        "gopher://127.0.0.1:70/",
    ],
)
def test_ssrf_blocked_urls_return_422_and_never_fetched(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, blocked_url: str
) -> None:
    requests_made: list[str] = []

    def forbidden_get(self: Any, url: str, **kwargs: Any) -> Any:
        requests_made.append(str(url))
        raise AssertionError(f"httpx.Client.get should never be called for blocked URL {url}")

    monkeypatch.setattr(main_module.httpx.Client, "get", forbidden_get)

    resp = client.post("/api/onboard/url", json={"url": blocked_url, "fetch_live": True})
    assert resp.status_code == 422, f"Expected 422 for {blocked_url}, got {resp.status_code}: {resp.text}"
    assert requests_made == []


def test_ssrf_dns_rebinding_or_private_resolution_blocked_without_fetching(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests_made: list[str] = []

    def forbidden_get(self: Any, url: str, **kwargs: Any) -> Any:
        requests_made.append(str(url))
        raise AssertionError(f"httpx.Client.get should never be called when DNS resolves to private IP: {url}")

    monkeypatch.setattr(main_module.httpx.Client, "get", forbidden_get)

    for private_ip in ("127.0.0.1", "10.12.34.56", "169.254.169.254", "192.168.0.10"):
        monkeypatch.setattr(
            main_module.socket,
            "getaddrinfo",
            lambda host, port, proto=0, ip=private_ip: [
                (main_module.socket.AF_INET, main_module.socket.SOCK_STREAM, 6, "", (ip, 0))
            ],
        )
        resp = client.post("/api/onboard/url", json={"url": "https://evil-internal.example.com", "fetch_live": True})
        assert resp.status_code == 422
        assert requests_made == []


def test_ssrf_redirect_hops_rechecked_and_blocked(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetched_urls: list[str] = []

    def fake_getaddrinfo(host: str, port: Any, proto: int = 0) -> list[Any]:
        if host in {"public.example.com", "hop2.example.com"}:
            return [(main_module.socket.AF_INET, main_module.socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
        if host == "internal-alias.example.com":
            return [(main_module.socket.AF_INET, main_module.socket.SOCK_STREAM, 6, "", ("10.0.0.42", 0))]
        return [(main_module.socket.AF_INET, main_module.socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]

    monkeypatch.setattr(main_module.socket, "getaddrinfo", fake_getaddrinfo)

    class RedirectResp:
        def __init__(self, status_code: int, location: str, text: str = "") -> None:
            self.status_code = status_code
            self.headers = {"location": location}
            self.text = text

    # Case 1: Redirect from public URL to http://127.0.0.1:3101/
    def mock_get_to_loopback(self: Any, url: str, **kwargs: Any) -> Any:
        fetched_urls.append(str(url))
        if str(url) == "https://public.example.com":
            return RedirectResp(302, "http://127.0.0.1:3101/secret")
        raise AssertionError(f"Should never fetch redirect target {url}")

    monkeypatch.setattr(main_module.httpx.Client, "get", mock_get_to_loopback)

    resp = client.post("/api/onboard/url", json={"url": "https://public.example.com", "fetch_live": True})
    assert resp.status_code == 422
    assert fetched_urls == ["https://public.example.com"]

    # Case 2: Multi-hop redirect where hop 2 redirects to a hostname resolving to 10.0.0.42
    fetched_urls.clear()

    def mock_get_multi_hop(self: Any, url: str, **kwargs: Any) -> Any:
        fetched_urls.append(str(url))
        if str(url) == "https://public.example.com":
            return RedirectResp(301, "https://hop2.example.com/step")
        if str(url) == "https://hop2.example.com/step":
            return RedirectResp(302, "https://internal-alias.example.com/admin")
        raise AssertionError(f"Should never fetch internal redirect target {url}")

    monkeypatch.setattr(main_module.httpx.Client, "get", mock_get_multi_hop)

    resp2 = client.post("/api/onboard/url", json={"url": "https://public.example.com", "fetch_live": True})
    assert resp2.status_code == 422
    assert fetched_urls == ["https://public.example.com", "https://hop2.example.com/step"]


def test_logo_svg_sanitization_strips_xss_handlers_scripts_hrefs_and_foreignobject(
    client: TestClient,
) -> None:
    """
    Verify QONTEXT-9: POST /api/brand/logos and PATCH /api/brand/logos/{id} must sanitize SVG
    payloads on save by stripping <script>, on* event handlers, javascript:/external hrefs,
    and <foreignObject>, while keeping valid vector geometry intact.
    """
    malicious_svg = (
        '<svg viewBox="0 0 64 64" onload="alert(1)" ONERROR=alert(document.cookie)>'
        '<script>alert("xss")</script>'
        '<foreignObject width="64" height="64">'
        '<body xmlns="http://www.w3.org/1999/xhtml"><iframe src="javascript:alert(2)"></iframe></body>'
        "</foreignObject>"
        '<a href="javascript:alert(3)" xlink:href="https://evil.example.com/payload.svg">'
        '<circle cx="32" cy="32" r="20" fill="#FF4F1F" onclick="evil()" onmouseover=\'steal()\' />'
        "</a>"
        '<image href="https://evil.example.com/beacon.png" xlink:href="data:text/html,<script>alert(4)</script>" />'
        '<use href="#local-symbol" />'
        "</svg>"
    )

    post_resp = client.post(
        "/api/brand/logos",
        json={
            "name": "Untrusted Upload Mark",
            "variant": "Security Test Lockup",
            "svg": malicious_svg,
            "background": "#F7F5F0",
            "clearspace": "16px",
        },
    )
    assert post_resp.status_code == 200
    saved_item = post_resp.json()["item"]
    stored_svg = saved_item["svg"]

    # Safe vector geometry and local fragment reference remain intact
    assert stored_svg.startswith("<svg")
    assert 'xmlns="http://www.w3.org/2000/svg"' in stored_svg
    assert '<circle cx="32" cy="32" r="20" fill="#FF4F1F"' in stored_svg
    assert 'href="#local-symbol"' in stored_svg

    # All XSS vectors are stripped before persistence
    lower_svg = stored_svg.lower()
    assert "<script" not in lower_svg
    assert "foreignobject" not in lower_svg
    assert "<iframe" not in lower_svg
    assert "onload" not in lower_svg
    assert "onerror" not in lower_svg
    assert "onclick" not in lower_svg
    assert "onmouseover" not in lower_svg
    assert "javascript:" not in lower_svg
    assert "evil.example.com" not in lower_svg
    assert "data:text/html" not in lower_svg

    # Verify GET /api/brand returns the persisted sanitized SVG without handlers
    brand_logos = client.get("/api/brand").json()["brand"]["logos"]
    persisted_logo = next(l for l in brand_logos if l["id"] == saved_item["id"])
    assert "onerror" not in persisted_logo["svg"].lower()
    assert "<script" not in persisted_logo["svg"].lower()
    assert "foreignobject" not in persisted_logo["svg"].lower()

    # Verify PATCH /api/brand/logos/{id} also sanitizes updated SVG payloads
    patch_payload = (
        '<svg viewBox="0 0 32 32" onfocus="alert(9)">'
        '<script type="text/javascript">fetch("https://evil.tld")</script>'
        '<foreignObject><div onclick="bad()">x</div></foreignObject>'
        '<rect x="4" y="4" width="24" height="24" fill="#0B0C0E" onauxclick="hack()" '
        'href="http://attacker.tld/x" />'
        "</svg>"
    )
    patch_resp = client.patch(
        f"/api/brand/logos/{saved_item['id']}",
        json={"svg": patch_payload},
    )
    assert patch_resp.status_code == 200
    patched_svg = patch_resp.json()["item"]["svg"]
    assert '<rect x="4" y="4" width="24" height="24" fill="#0B0C0E"' in patched_svg
    assert "onfocus" not in patched_svg.lower()
    assert "onauxclick" not in patched_svg.lower()
    assert "onclick" not in patched_svg.lower()
    assert "<script" not in patched_svg.lower()
    assert "foreignobject" not in patched_svg.lower()
    assert "attacker.tld" not in patched_svg.lower()


def test_frontend_renders_logos_via_img_data_uri_and_not_raw_svg_innerhtml(
    client: TestClient,
) -> None:
    js_resp = client.get("/static/app.js")
    assert js_resp.status_code == 200
    js_code = js_resp.text
    assert "data:image/svg+xml" in js_code
    assert "<img" in js_code
    assert "${svgContent}" not in js_code
    assert "${logoSvg}" not in js_code


def test_16_concurrent_writes_plus_reads_preserve_every_change(
    client: TestClient,
) -> None:
    """
    Verify QONTEXT-10: 16 concurrent write threads plus concurrent read threads
    serialize via STATE_LOCK and atomic os.replace without losing any updates or reading torn JSON.
    """
    init_resp = client.get("/api/brand")
    assert init_resp.status_code == 200

    num_writers = 16
    num_readers = 8
    barrier = threading.Barrier(num_writers + num_readers)

    def writer_task(idx: int) -> tuple[int, str, str]:
        thread_client = TestClient(app)
        expected_name = f"Concurrent Token {idx:02d}"
        expected_hex = f"#10{idx:02X}AA"
        barrier.wait(timeout=10.0)
        resp = thread_client.post(
            "/api/brand/colors",
            json={
                "name": expected_name,
                "hex": expected_hex,
                "role": f"Role {idx}",
                "usage": f"Concurrent usage {idx}",
                "confidence": round(idx / 20.0, 2),
            },
        )
        assert resp.status_code == 200, f"Writer {idx} failed: {resp.text}"
        created_id = resp.json()["item"]["id"]
        return idx, created_id, expected_name

    def reader_task(idx: int) -> int:
        thread_client = TestClient(app)
        barrier.wait(timeout=10.0)
        for _ in range(3):
            resp = thread_client.get("/api/brand")
            assert resp.status_code == 200, f"Reader {idx} failed: {resp.text}"
            brand = resp.json()["brand"]
            assert isinstance(brand.get("colors"), list)
        return idx

    with ThreadPoolExecutor(max_workers=num_writers + num_readers) as pool:
        writer_futures = [pool.submit(writer_task, i) for i in range(num_writers)]
        reader_futures = [pool.submit(reader_task, i) for i in range(num_readers)]

        writer_results = [f.result(timeout=20.0) for f in writer_futures]
        for rf in reader_futures:
            rf.result(timeout=20.0)

    final_resp = client.get("/api/brand")
    assert final_resp.status_code == 200
    final_colors = final_resp.json()["brand"]["colors"]
    final_by_id = {c["id"]: c for c in final_colors}
    final_names = {c["name"] for c in final_colors}

    assert len(writer_results) == 16
    for idx, created_id, expected_name in writer_results:
        assert created_id in final_by_id, f"Lost concurrent write {idx} ({created_id})"
        assert expected_name in final_names


def test_corrupted_state_file_returns_500_and_does_not_reseed(
    client: TestClient, isolated_state_file: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """
    Verify QONTEXT-10: A JSON parse error on the state file must log an error, return 500,
    and leave the corrupted file untouched instead of silently reseeding and wiping user state.
    """
    corrupted_raw = "{broken json: user precious edits that must not be overwritten"
    isolated_state_file.write_text(corrupted_raw, encoding="utf-8")

    with caplog.at_level("ERROR"):
        get_resp = client.get("/api/brand")
        assert get_resp.status_code == 500
        assert "Corrupted brand state file" in get_resp.json()["detail"]

        post_resp = client.post("/api/brand/colors", json={"name": "Valid Name", "hex": "#112233"})
        assert post_resp.status_code == 500

    assert any("Failed to parse brand state file" in rec.message for rec in caplog.records)
    # File on disk must NOT be overwritten with default seed state
    assert isolated_state_file.read_text(encoding="utf-8") == corrupted_raw


def test_field_validation_limits_return_422(client: TestClient) -> None:
    """
    Verify QONTEXT-10 field limits:
    - confidence must be 0..1
    - reject blank name / company_name
    - cap text fields at 2,000 chars
    - cap SVG at 50KB (51,200 bytes)
    - invalid inputs return 422
    """
    # 1. Confidence out of 0..1 range -> 422
    for bad_conf in (-0.01, -1.0, 1.01, 2.5):
        resp = client.post(
            "/api/brand/colors",
            json={"name": "Test Swatch", "hex": "#112233", "confidence": bad_conf},
        )
        assert resp.status_code == 422, f"Expected 422 for confidence={bad_conf}"

        patch_resp = client.patch(
            "/api/brand/colors/col-1",
            json={"confidence": bad_conf},
        )
        assert patch_resp.status_code == 422, f"Expected 422 on PATCH for confidence={bad_conf}"

    # Valid boundary confidence values 0.0 and 1.0 -> 200
    for good_conf in (0.0, 0.5, 1.0):
        ok_resp = client.patch("/api/brand/colors/col-1", json={"confidence": good_conf})
        assert ok_resp.status_code == 200
        assert ok_resp.json()["item"]["confidence"] == good_conf

    # 2. Reject blank name and blank company_name -> 422
    for blank in ("", "   ", "\t\n"):
        meta_resp = client.put("/api/brand/meta", json={"company_name": blank})
        assert meta_resp.status_code == 422, f"Expected 422 for blank company_name={blank!r}"

        color_post = client.post("/api/brand/colors", json={"name": blank, "hex": "#112233"})
        assert color_post.status_code == 422, f"Expected 422 for blank color name={blank!r}"

        logo_post = client.post("/api/brand/logos", json={"name": blank})
        assert logo_post.status_code == 422, f"Expected 422 for blank logo name={blank!r}"

        color_patch = client.patch("/api/brand/colors/col-1", json={"name": blank})
        assert color_patch.status_code == 422, f"Expected 422 for PATCH blank name={blank!r}"

    # 3. Cap text fields at 2,000 chars -> 422
    too_long_text = "a" * 2001
    exact_limit_text = "b" * 2000

    assert client.put("/api/brand/meta", json={"tagline": too_long_text}).status_code == 422
    assert client.put("/api/brand/meta", json={"summary": too_long_text}).status_code == 422
    assert client.put("/api/brand/meta", json={"company_name": too_long_text}).status_code == 422
    assert client.post("/api/brand/colors", json={"name": "Valid", "usage": too_long_text}).status_code == 422
    assert client.patch("/api/brand/colors/col-1", json={"agent_guidance": too_long_text}).status_code == 422
    assert client.post("/api/brand/examples", json={"title": "Valid", "snippet": too_long_text}).status_code == 422
    assert client.post("/api/brand/rules", json={"do": too_long_text}).status_code == 422
    assert client.post("/api/onboard/url", json={"url": "https://example.com", "notes": too_long_text, "fetch_live": False}).status_code == 422

    # Exactly 2,000 chars succeeds
    ok_text_resp = client.patch("/api/brand/colors/col-1", json={"usage": exact_limit_text})
    assert ok_text_resp.status_code == 200
    assert len(ok_text_resp.json()["item"]["usage"]) == 2000

    # 4. Cap SVG at 50KB (51,200 bytes) -> 422
    oversized_svg = '<svg viewBox="0 0 64 64">' + ("<rect width='1' height='1'/>" * 2000) + "</svg>"
    assert len(oversized_svg.encode("utf-8")) > 50 * 1024

    svg_post = client.post(
        "/api/brand/logos",
        json={"name": "Oversized Logo", "svg": oversized_svg},
    )
    assert svg_post.status_code == 422

    svg_patch = client.patch(
        "/api/brand/logos/log-1",
        json={"svg": oversized_svg},
    )
    assert svg_patch.status_code == 422

    # SVG under 50KB succeeds
    valid_svg = '<svg viewBox="0 0 64 64"><circle cx="32" cy="32" r="16" fill="#FF4F1F"/></svg>'
    ok_svg = client.patch("/api/brand/logos/log-1", json={"svg": valid_svg})
    assert ok_svg.status_code == 200