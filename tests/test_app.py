from __future__ import annotations

import base64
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
    monkeypatch.delenv("GRADIUM_API_KEY", raising=False)
    main_module.reset_rate_limits_and_cache()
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


def test_qontext_14_input_max_length_caps(client: TestClient) -> None:
    """
    Verify QONTEXT-14 max_length limits:
    - url max_length = 2048
    - notes max_length = 2000
    - context max_length = 1000
    """
    base_prefix = "https://example.com/"
    url_2048 = base_prefix + ("a" * (2048 - len(base_prefix)))
    url_2049 = base_prefix + ("a" * (2049 - len(base_prefix)))
    assert len(url_2048) == 2048
    assert len(url_2049) == 2049

    # URL over 2048 rejected with 422; URL at 2048 accepted
    assert client.post("/api/onboard/url", json={"url": url_2049, "fetch_live": False}).status_code == 422
    assert client.put("/api/brand/meta", json={"url": url_2049}).status_code == 422
    assert client.post("/api/onboard/url", json={"url": url_2048, "fetch_live": False}).status_code == 200

    # Notes over 2000 rejected with 422; notes at 2000 accepted
    assert (
        client.post(
            "/api/onboard/url",
            json={"url": "https://example.com", "notes": "n" * 2001, "fetch_live": False},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/onboard/url",
            json={"url": "https://example.com", "notes": "n" * 2000, "fetch_live": False},
        ).status_code
        == 200
    )

    # Context over 1000 rejected with 422; context at 1000 accepted
    assert (
        client.post(
            "/api/brand/guidance/enhance",
            json={"section": "colors", "item_id": "col-1", "context": "c" * 1001},
        ).status_code
        == 422
    )
    ok_ctx = client.post(
        "/api/brand/guidance/enhance",
        json={"section": "colors", "item_id": "col-1", "context": "c" * 1000},
    )
    assert ok_ctx.status_code == 200


def test_qontext_14_per_ip_rate_limit_11th_call_returns_429_without_calling_gemini(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify QONTEXT-14 per-IP limit (~10/min):
    10 calls in a minute succeed; the 11th call in a minute returns HTTP 429 without calling Gemini.
    """
    monkeypatch.setenv("GEMINI_API_KEY", "test-fake-gemini-key")
    gemini_calls = 0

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
                                {"text": json.dumps({"agent_guidance": "Enforce strict AA contrast."})}
                            ]
                        }
                    }
                ]
            }

    original_post = main_module.httpx.Client.post

    def counting_post(self: Any, url: str, **kwargs: Any) -> Any:
        nonlocal gemini_calls
        if "generativelanguage.googleapis.com" in str(url):
            gemini_calls += 1
            return DummyGuidanceResponse()
        return original_post(self, url, **kwargs)

    monkeypatch.setattr(main_module.httpx.Client, "post", counting_post)

    # First 10 calls within the minute succeed
    for i in range(10):
        resp = client.post(
            "/api/brand/guidance/enhance",
            json={"section": "colors", "item_id": "col-1", "context": f"Rule {i}"},
        )
        assert resp.status_code == 200, f"Call {i + 1} failed unexpectedly: {resp.text}"

    assert gemini_calls == 10

    # 11th call within the minute must return 429 and NOT call Gemini
    resp_11 = client.post(
        "/api/brand/guidance/enhance",
        json={"section": "colors", "item_id": "col-1", "context": "Rule 11"},
    )
    assert resp_11.status_code == 429
    assert gemini_calls == 10

    # 11th call to /api/onboard/url from the same IP also returns 429 without calling Gemini
    onboard_11 = client.post(
        "/api/onboard/url",
        json={"url": "https://rate-limited-11.io", "fetch_live": False},
    )
    assert onboard_11.status_code == 429
    assert gemini_calls == 10

    # A different IP still has its own 10/min budget
    other_ip_resp = client.post(
        "/api/brand/guidance/enhance",
        json={"section": "colors", "item_id": "col-1"},
        headers={"X-Forwarded-For": "203.0.113.42"},
    )
    assert other_ip_resp.status_code == 200
    assert gemini_calls == 11


def test_qontext_14_daily_cap_falls_back_to_heuristics_without_calling_gemini(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify QONTEXT-14 daily cap:
    Once the daily Gemini cap is reached, both /api/onboard/url and /api/brand/guidance/enhance
    fall back to deterministic heuristics without calling Gemini.
    """
    monkeypatch.setenv("GEMINI_API_KEY", "test-fake-gemini-key")
    monkeypatch.setattr(main_module, "DAILY_GEMINI_CAP", 2)
    gemini_calls = 0

    class DummyGeminiResponse:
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
                                            "company_name": "GeminiCo",
                                            "agent_guidance": "Gemini synthesized guidance.",
                                        }
                                    )
                                }
                            ]
                        }
                    }
                ]
            }

    original_post = main_module.httpx.Client.post

    def counting_post(self: Any, url: str, **kwargs: Any) -> Any:
        nonlocal gemini_calls
        if "generativelanguage.googleapis.com" in str(url):
            gemini_calls += 1
            return DummyGeminiResponse()
        return original_post(self, url, **kwargs)

    monkeypatch.setattr(main_module.httpx.Client, "post", counting_post)

    # Call 1 & 2 use Gemini (up to DAILY_GEMINI_CAP = 2)
    r1 = client.post("/api/brand/guidance/enhance", json={"section": "colors", "item_id": "col-1"})
    assert r1.status_code == 200
    assert r1.json()["source"] == "gemini"
    assert gemini_calls == 1

    r2 = client.post("/api/onboard/url", json={"url": "https://first-daily.io", "fetch_live": False})
    assert r2.status_code == 200
    assert r2.json()["source"] == "gemini"
    assert gemini_calls == 2

    # Call 3 & 4 exceed daily cap -> fall back to heuristic without calling Gemini
    r3 = client.post(
        "/api/brand/guidance/enhance",
        json={"section": "colors", "item_id": "col-1", "context": "Fallback check"},
    )
    assert r3.status_code == 200
    assert r3.json()["source"] == "heuristic"
    assert "Fallback check" in r3.json()["agent_guidance"]
    assert gemini_calls == 2

    r4 = client.post("/api/onboard/url", json={"url": "https://second-daily.io", "fetch_live": False})
    assert r4.status_code == 200
    assert r4.json()["source"] == "heuristic"
    assert gemini_calls == 2


def test_qontext_14_onboard_caches_by_normalized_url(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify QONTEXT-14 onboarding cache by normalized URL:
    Repeated onboarding requests for equivalent URLs (e.g. 'veloce.ai', 'https://VELOCE.AI/')
    reuse the cached synthesis without making duplicate Gemini calls.
    """
    monkeypatch.setenv("GEMINI_API_KEY", "test-fake-gemini-key")
    gemini_calls = 0

    class DummyOnboardResponse:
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
                                            "company_name": "Cached Veloce",
                                            "tagline": "Cached precision brand",
                                            "summary": "Synthesized once and cached.",
                                        }
                                    )
                                }
                            ]
                        }
                    }
                ]
            }

    original_post = main_module.httpx.Client.post

    def counting_post(self: Any, url: str, **kwargs: Any) -> Any:
        nonlocal gemini_calls
        if "generativelanguage.googleapis.com" in str(url):
            gemini_calls += 1
            return DummyOnboardResponse()
        return original_post(self, url, **kwargs)

    monkeypatch.setattr(main_module.httpx.Client, "post", counting_post)

    # First request populates cache and calls Gemini once
    first = client.post("/api/onboard/url", json={"url": "veloce.ai", "fetch_live": False})
    assert first.status_code == 200
    assert first.json()["source"] == "gemini"
    assert first.json()["cached"] is False
    assert gemini_calls == 1

    # Second request with differently formatted equivalent URL hits cache and does NOT call Gemini
    second = client.post("/api/onboard/url", json={"url": "https://VELOCE.AI/", "fetch_live": False})
    assert second.status_code == 200
    assert second.json()["source"] == "gemini"
    assert second.json()["cached"] is True
    assert second.json()["proposal"]["company_name"] == "Cached Veloce"
    assert gemini_calls == 1


def test_qontext_2_url_onboarding_proposes_colours_type_voice_rules_and_user_accepts_or_edits_each(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify QONTEXT-2:
    Paste a company URL; Gemini proposes colours, type, voice and do/don't rules;
    the user accepts or edits each.
    """
    monkeypatch.setenv("GEMINI_API_KEY", "test-fake-gemini-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")

    gemini_proposal_payload = {
        "company_name": "Atelier Orbit",
        "tagline": "Precision spatial computing interfaces.",
        "summary": "High-contrast warm editorial grid with cobalt accents.",
        "colors": [
            {
                "name": "Orbit Cobalt",
                "hex": "#1E40AF",
                "role": "Primary Accent",
                "usage": "Primary buttons and active links.",
                "agent_guidance": "Bind to --brand-orbit-cobalt for primary triggers.",
                "confidence": 0.96,
            }
        ],
        "typography": [
            {
                "role": "Display Headlines",
                "family": "Fraunces",
                "fallback": "Georgia, serif",
                "weight": "600",
                "scale": "3rem / 1.08 line-height",
                "usage": "Hero titles",
                "agent_guidance": "Set all H1 headings in Fraunces sentence case.",
            }
        ],
        "voice": [
            {
                "pillar": "Tactile Clarity",
                "description": "Use concrete spatial nouns and measurable latency numbers.",
                "example": "Render 120fps spatial canvases with zero frame drops.",
                "agent_guidance": "Lead with measurable outcomes.",
            }
        ],
        "rules": [
            {
                "category": "Colour & Contrast",
                "do": "Keep 85% of surfaces in warm neutral canvas.",
                "dont": "Never layer neon gradients behind body text.",
                "agent_guidance": "Verify >= 7:1 contrast on body text.",
            }
        ],
    }

    class DummyGeminiOnboardingResp:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": json.dumps(gemini_proposal_payload)}]
                        }
                    }
                ]
            }

    original_post = main_module.httpx.Client.post

    def mock_gemini_post(self: Any, url: str, **kwargs: Any) -> Any:
        if "generativelanguage.googleapis.com" in str(url):
            return DummyGeminiOnboardingResp()
        return original_post(self, url, **kwargs)

    monkeypatch.setattr(main_module.httpx.Client, "post", mock_gemini_post)

    # 1. Paste company URL -> Gemini proposes colours, type, voice, and do/don't rules
    onboard_resp = client.post(
        "/api/onboard/url",
        json={"url": "https://atelier-orbit.io", "fetch_live": False},
    )
    assert onboard_resp.status_code == 200
    onboard_data = onboard_resp.json()
    assert onboard_data["source"] == "gemini"
    proposal = onboard_data["proposal"]
    for key in ("colors", "typography", "voice", "rules"):
        assert len(proposal[key]) >= 1
        assert all(item["status"] == "proposed" for item in proposal[key])

    brand = onboard_data["brand"]
    prop_color = next(c for c in brand["colors"] if c["name"] == "Orbit Cobalt")
    prop_type = next(t for t in brand["typography"] if t["family"] == "Fraunces")
    prop_voice = next(v for v in brand["voice"] if v["pillar"] == "Tactile Clarity")
    prop_rule = next(r for r in brand["rules"] if r["category"] == "Colour & Contrast")

    assert prop_color["status"] == "proposed"
    assert prop_type["status"] == "proposed"
    assert prop_voice["status"] == "proposed"
    assert prop_rule["status"] == "proposed"

    # 2. User accepts colour via POST /api/brand/colors/{id}/accept
    acc_color = client.post(f"/api/brand/colors/{prop_color['id']}/accept")
    assert acc_color.status_code == 200
    assert acc_color.json()["item"]["status"] == "accepted"

    # 3. User edits and accepts typography via PATCH /api/brand/typography/{id}
    edit_type = client.patch(
        f"/api/brand/typography/{prop_type['id']}",
        json={"family": "Fraunces Variable", "weight": "500 / 600", "status": "accepted"},
    )
    assert edit_type.status_code == 200
    assert edit_type.json()["item"]["family"] == "Fraunces Variable"
    assert edit_type.json()["item"]["status"] == "accepted"

    # 4. User edits and accepts voice via POST /api/brand/voice/{id}/accept with payload edits
    edit_voice = client.post(
        f"/api/brand/voice/{prop_voice['id']}/accept",
        json={"pillar": "Tactile Spatial Clarity", "example": "Sub-millisecond spatial response."},
    )
    assert edit_voice.status_code == 200
    assert edit_voice.json()["item"]["pillar"] == "Tactile Spatial Clarity"
    assert edit_voice.json()["item"]["status"] == "accepted"

    # 5. User edits and accepts do/don't rule via PATCH /api/brand/rules/{id}
    edit_rule = client.patch(
        f"/api/brand/rules/{prop_rule['id']}",
        json={
            "do": "Keep 90% of surfaces in warm neutral canvas.",
            "dont": "Never use multi-stop neon gradients.",
            "status": "accepted",
        },
    )
    assert edit_rule.status_code == 200
    assert edit_rule.json()["item"]["do"] == "Keep 90% of surfaces in warm neutral canvas."
    assert edit_rule.json()["item"]["status"] == "accepted"


def test_qontext_3_brand_json_and_skill_md_exports_for_agents(client: TestClient) -> None:
    """
    Verify QONTEXT-3:
    GET /brand.json and GET /skill.md export structured machine-readable tokens and agent skill instructions.
    """
    # 1. GET /brand.json (and /api/brand.json alias)
    resp_json = client.get("/brand.json")
    assert resp_json.status_code == 200
    assert "application/json" in resp_json.headers.get("content-type", "")
    bdata = resp_json.json()
    assert bdata["company_name"] == "Qontext"
    assert bdata["schema_version"] == "1.0"
    assert bdata["endpoints"]["brand_json"] == "/brand.json"
    assert bdata["endpoints"]["skill_md"] == "/skill.md"
    assert bdata["endpoints"]["check"] == "/check"
    assert "--brand-obsidian-ink" in bdata["tokens"]["colors"]
    assert bdata["tokens"]["colors"]["--brand-obsidian-ink"]["hex"] == "#0B0C0E"
    assert "--font-display-headlines" in bdata["tokens"]["typography"]
    for sec in ("logos", "colors", "typography", "voice", "examples", "rules"):
        assert len(bdata[sec]) >= 1
        assert all(item.get("agent_guidance") for item in bdata[sec])

    alias_json = client.get("/api/brand.json")
    assert alias_json.status_code == 200
    assert alias_json.json()["company_name"] == "Qontext"

    # 2. GET /skill.md (and /api/skill.md alias)
    resp_skill = client.get("/skill.md")
    assert resp_skill.status_code == 200
    assert "text/markdown" in resp_skill.headers.get("content-type", "")
    skill_text = resp_skill.text
    assert "name: qontext-brand-system" in skill_text
    assert "GET /brand.json" in skill_text
    assert "POST /check" in skill_text
    assert "Measured Rules" in skill_text
    assert "Judgement Calls" in skill_text
    assert "## 1. Logo System & Mark Guidance" in skill_text
    assert "## 2. Colour System (Measured Hex Tokens)" in skill_text
    assert "#0B0C0E" in skill_text
    assert "Instrument Serif" in skill_text

    alias_skill = client.get("/api/skill.md")
    assert alias_skill.status_code == 200
    assert alias_skill.text == skill_text


def test_qontext_3_post_check_copy_and_html_measured_vs_judgement_violations_with_fixes(
    client: TestClient,
) -> None:
    """
    Verify QONTEXT-3:
    POST /check takes a piece of copy or HTML and returns violations
    (measured rules vs. judgement calls) with concrete fixes and corrected output.
    """
    # 1. Check drifted copy containing both measured rules (ALL CAPS, banned buzzwords, '!')
    #    and judgement calls (rhetorical question, hedging 'sort of'/'maybe', vague adjectives)
    drifted_copy = (
        "ARE YOU TIRED OF BRAND DRIFT? "
        "Maybe Qontext can sort of supercharge your revolutionary workflow with next-gen magic and intuitive AI!"
    )
    resp_copy = client.post("/check", json={"content": drifted_copy})
    assert resp_copy.status_code == 200
    copy_data = resp_copy.json()
    assert copy_data["format"] == "copy"
    assert copy_data["passed"] is False
    assert copy_data["score"] < 100
    assert copy_data["counts"]["measured"] >= 3
    assert copy_data["counts"]["judgement"] >= 2
    assert len(copy_data["measured_violations"]) == copy_data["counts"]["measured"]
    assert len(copy_data["judgement_violations"]) == copy_data["counts"]["judgement"]

    # Every violation must distinguish type ('measured' vs 'judgement') and provide a concrete fix
    for mv in copy_data["measured_violations"]:
        assert mv["type"] == "measured"
        assert mv["fix"]
        assert mv["message"]
    for jv in copy_data["judgement_violations"]:
        assert jv["type"] == "judgement"
        assert jv["fix"]
        assert jv["message"]

    # Fixed content strips exclamation marks and replaces banned buzzwords
    assert "!" not in copy_data["fixed_content"]
    assert "supercharge" not in copy_data["fixed_content"].lower()

    # 2. Check off-brand HTML (off-palette hex, unapproved font family, CSS gradient, ALL CAPS H1, hedging)
    drifted_html = (
        '<section style="background: linear-gradient(90deg, #FF00FF, #00FFFF); color: #123456; font-family: Comic Sans MS, cursive;">'
        "<h1>UNLEASH REVOLUTIONARY BRAND MAGIC!</h1>"
        "<p>We sort of think our intuitive platform will maybe help your team build better.</p>"
        "</section>"
    )
    resp_html = client.post("/check", json={"html": drifted_html})
    assert resp_html.status_code == 200
    html_data = resp_html.json()
    assert html_data["format"] == "html"
    assert html_data["passed"] is False

    measured_cats = {v["category"] for v in html_data["measured_violations"]}
    assert "Colour Tokens" in measured_cats
    assert "Typography Tokens" in measured_cats
    assert "Colour & Surfaces" in measured_cats
    assert "Typographic Casing" in measured_cats
    assert len(html_data["judgement_violations"]) >= 1

    # Verify fixes are applied in fixed_content (off-palette hexes & Comic Sans replaced with brand tokens)
    fixed_html = html_data["fixed_content"]
    assert "Comic Sans MS" not in fixed_html
    assert "Instrument Serif" in fixed_html
    assert "#123456" not in fixed_html
    assert "!" not in fixed_html

    # 3. Check clean on-brand HTML passes with 0 violations and score 100
    clean_html = (
        '<section style="background: #F7F5F0; color: #0B0C0E; font-family: \'Instrument Serif\', serif;">'
        "<h1>Taste codified for every agent you run.</h1>"
        "<p>Codify typographic hierarchy and token rules so every agent ships on-brand on the first pass.</p>"
        "</section>"
    )
    resp_clean = client.post("/api/check", json={"content": clean_html})
    assert resp_clean.status_code == 200
    clean_data = resp_clean.json()
    assert clean_data["passed"] is True
    assert clean_data["score"] == 100
    assert clean_data["measured_violations"] == []
    assert clean_data["judgement_violations"] == []
    assert clean_data["violations"] == []

    # 4. Empty content returns 422
    empty_resp = client.post("/check", json={"content": "   "})
    assert empty_resp.status_code == 422


def test_qontext_3_post_check_with_mocked_gemini(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify QONTEXT-3 POST /check uses Gemini when GEMINI_API_KEY is configured to evaluate
    judgement calls while combining deterministic measured rule checks.
    """
    monkeypatch.setenv("GEMINI_API_KEY", "test-fake-gemini-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")

    mock_gemini_check = {
        "judgement_violations": [
            {
                "category": "Tone of Voice (Architectural Clarity)",
                "rule": "Speak with the precision of a principal designer and systems engineer",
                "severity": "warning",
                "excerpt": "We hope you enjoy our cool new tool",
                "message": "Casual phrasing lacks architectural clarity and concrete design mechanisms.",
                "fix": "Rewrite as: 'Qontext enforces typographic hierarchy and colour tokens across every agent workflow.'",
                "replacement": "Qontext enforces typographic hierarchy and colour tokens across every agent workflow.",
                "confidence": 0.94,
                "needs_human_review": True,
            }
        ],
        "fixed_content": "<div style=\"color: #0B0C0E;\">Qontext enforces typographic hierarchy and colour tokens across every agent workflow.</div>",
        "summary": "1 measured token violation and 1 tone-of-voice judgement call fixed via Gemini.",
    }

    class DummyCheckResponse:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {
                "candidates": [
                    {"content": {"parts": [{"text": json.dumps(mock_gemini_check)}]}}
                ]
            }

    original_post = main_module.httpx.Client.post

    def mock_post(self: Any, url: str, **kwargs: Any) -> Any:
        if "generativelanguage.googleapis.com" in str(url):
            assert kwargs["headers"]["x-goog-api-key"] == "test-fake-gemini-key"
            return DummyCheckResponse()
        return original_post(self, url, **kwargs)

    monkeypatch.setattr(main_module.httpx.Client, "post", mock_post)

    resp = client.post(
        "/check",
        json={
            "copy": '<div style="color: #FF00AA;">We hope you enjoy our cool new tool!</div>',
            "context": "Landing page subheadline",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["source"] == "gemini"
    assert data["needs_human_review"] is True
    assert len(data["measured_violations"]) >= 2  # #FF00AA off-palette + '!' exclamation mark
    assert len(data["judgement_violations"]) == 1
    assert data["judgement_violations"][0]["type"] == "judgement"
    assert "Architectural Clarity" in data["judgement_violations"][0]["category"]
    assert "Qontext enforces typographic hierarchy" in data["judgement_violations"][0]["fix"]
    assert "#0B0C0E" in data["fixed_content"]


def test_qontext_19_brand_voice_id_stored_and_editable_and_hear_it_tts(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify QONTEXT-19 Feature (1):
    - voice_id is stored per brand in brand JSON and editable via PUT /api/brand/meta.
    - 'Hear it' (POST /api/voice/tts) speaks copy or tone-of-voice examples with the brand's voice_id
      by calling Gradium TTS (POST https://api.gradium.ai/api/speech/tts) and parsing the NDJSON stream.
    """
    # 1. Check initial brand has voice_id and voice catalog endpoint works
    brand_resp = client.get("/api/brand")
    assert brand_resp.status_code == 200
    brand = brand_resp.json()["brand"]
    assert brand["voice_id"] == "2rvLkgYrTjtRKncj"

    catalog_resp = client.get("/api/voice/catalog")
    assert catalog_resp.status_code == 200
    assert catalog_resp.json()["brand_voice_id"] == "2rvLkgYrTjtRKncj"
    assert any(v["id"] == "Bla6SbVMczYnOhfK" for v in catalog_resp.json()["voices"])

    # 2. Edit voice_id via PUT /api/brand/meta
    update_resp = client.put(
        "/api/brand/meta",
        json={"voice_id": "Bla6SbVMczYnOhfK"},
    )
    assert update_resp.status_code == 200
    assert update_resp.json()["brand"]["voice_id"] == "Bla6SbVMczYnOhfK"
    assert client.get("/brand.json").json()["voice_id"] == "Bla6SbVMczYnOhfK"

    # Blank voice_id returns 422
    assert client.put("/api/brand/meta", json={"voice_id": "   "}).status_code == 422

    # 3. Mock Gradium TTS NDJSON stream ('ready' message followed by base64 'audio' chunks)
    monkeypatch.setenv("GRADIUM_API_KEY", "gd_secret_test_key_999")
    fake_wav_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80>\x00\x00\x00}\x00\x00\x02\x00\x10\x00data\x00\x00\x00\x00"
    tts_calls: list[dict[str, Any]] = []

    class DummyGradiumTTSResp:
        status_code = 200
        headers = {"content-type": "application/x-ndjson"}

        def __init__(self) -> None:
            ndjson_lines = [
                json.dumps({"type": "ready", "request_id": "req-tts-1", "sample_rate": 48000}),
                json.dumps({"type": "text", "text": "Taste is the differentiator.", "start_s": 0.0, "stop_s": 1.2}),
                json.dumps({"type": "audio", "audio": base64.b64encode(fake_wav_bytes).decode("ascii")}),
            ]
            self.text = "\n".join(ndjson_lines)
            self.content = self.text.encode("utf-8")

        def raise_for_status(self) -> None:
            return None

    original_post = main_module.httpx.Client.post

    def mock_gradium_post(self: Any, url: str, **kwargs: Any) -> Any:
        if "api.gradium.ai/api/speech/tts" in str(url):
            assert kwargs["headers"]["x-api-key"] == "gd_secret_test_key_999"
            tts_calls.append(kwargs["json"])
            return DummyGradiumTTSResp()
        return original_post(self, url, **kwargs)

    monkeypatch.setattr(main_module.httpx.Client, "post", mock_gradium_post)

    tts_resp = client.post(
        "/api/voice/tts",
        json={"text": "Taste is the differentiator when anyone can generate volume."},
    )
    assert tts_resp.status_code == 200
    tts_data = tts_resp.json()
    assert tts_data["fallback"] is False
    assert tts_data["voice_id"] == "Bla6SbVMczYnOhfK"
    assert base64.b64decode(tts_data["audio"]) == fake_wav_bytes
    assert len(tts_calls) == 1
    assert tts_calls[0]["voice_id"] == "Bla6SbVMczYnOhfK"
    assert tts_calls[0]["text"] == "Taste is the differentiator when anyone can generate volume."


def test_qontext_19_check_spoken_draft_stt_to_check_logic_to_tts(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify QONTEXT-19 Feature (2):
    POST /api/voice (multipart audio) -> Gradium STT -> /api/check compliance logic -> reply_text
    -> Gradium TTS called with the reply_text -> returns {transcript, reply_text, audio (base64 wav), check}.
    """
    monkeypatch.setenv("GRADIUM_API_KEY", "gd_test_voice_pipeline_key")

    spoken_pitch = "WE ARE THRILLED TO ANNOUNCE OUR REVOLUTIONARY AI MAGIC! Maybe it will sort of supercharge your workflow!"
    fake_reply_wav = b"RIFF____WAVEfmt_reply_audio_bytes"
    stt_calls: list[dict[str, Any]] = []
    tts_calls: list[dict[str, Any]] = []

    class DummyGradiumSTTResp:
        status_code = 200
        headers = {"content-type": "application/x-ndjson"}

        def __init__(self) -> None:
            lines = [
                json.dumps({"type": "text", "text": "WE ARE THRILLED TO ANNOUNCE OUR REVOLUTIONARY AI MAGIC!", "start_s": 0.1}),
                json.dumps({"type": "text", "text": "Maybe it will sort of supercharge your workflow!", "start_s": 1.8}),
                json.dumps({"type": "end_text", "stop_s": 3.5}),
            ]
            self.text = "\n".join(lines)
            self.content = self.text.encode("utf-8")

        def raise_for_status(self) -> None:
            return None

    class DummyGradiumTTSResp:
        status_code = 200
        headers = {"content-type": "application/x-ndjson"}

        def __init__(self) -> None:
            lines = [
                json.dumps({"type": "ready", "request_id": "req-tts-reply", "sample_rate": 48000}),
                json.dumps({"type": "audio", "audio": base64.b64encode(fake_reply_wav).decode("ascii")}),
            ]
            self.text = "\n".join(lines)
            self.content = self.text.encode("utf-8")

        def raise_for_status(self) -> None:
            return None

    original_post = main_module.httpx.Client.post

    def mock_gradium_post(self: Any, url: str, **kwargs: Any) -> Any:
        url_str = str(url)
        if "api.gradium.ai/api/speech/asr" in url_str:
            assert kwargs["headers"]["x-api-key"] == "gd_test_voice_pipeline_key"
            stt_calls.append(kwargs)
            return DummyGradiumSTTResp()
        if "api.gradium.ai/api/speech/tts" in url_str:
            assert kwargs["headers"]["x-api-key"] == "gd_test_voice_pipeline_key"
            tts_calls.append(kwargs["json"])
            return DummyGradiumTTSResp()
        return original_post(self, url, **kwargs)

    monkeypatch.setattr(main_module.httpx.Client, "post", mock_gradium_post)

    sample_wav_input = b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\xc0]\x00\x00\x80\xbb\x00\x00\x02\x00\x10\x00data\x00\x00\x00\x00"
    resp = client.post(
        "/api/voice",
        files={"audio": ("pitch.wav", sample_wav_input, "audio/wav")},
    )
    assert resp.status_code == 200
    data = resp.json()

    # 1. STT produced transcript
    assert len(stt_calls) == 1
    assert data["transcript"] == spoken_pitch

    # 2. Existing /api/check compliance logic ran on the transcript and detected violations
    assert data["check"]["passed"] is False
    assert data["check"]["counts"]["measured"] >= 3
    assert data["check"]["counts"]["judgement"] >= 1
    assert data["reply_text"]
    assert "violation" in data["reply_text"].lower()

    # 3. Gradium TTS was called with the reply_text and brand voice_id
    assert len(tts_calls) == 1
    assert tts_calls[0]["text"] == data["reply_text"]
    assert tts_calls[0]["voice_id"] == "2rvLkgYrTjtRKncj"

    # 4. Audio returned as base64 wav
    assert data["audio"] == base64.b64encode(fake_reply_wav).decode("ascii")
    assert data["fallback"] is False


def test_qontext_19_oversize_audio_returns_413_without_calling_gradium(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify QONTEXT-19:
    Oversize audio (> 2 MB) returns HTTP 413 without calling Gradium.
    """
    monkeypatch.setenv("GRADIUM_API_KEY", "gd_test_oversize_key")
    gradium_called = False
    original_post = main_module.httpx.Client.post

    def forbidden_post(self: Any, url: str, **kwargs: Any) -> Any:
        nonlocal gradium_called
        if "gradium.ai" in str(url):
            gradium_called = True
            raise AssertionError("Gradium should never be called for oversized >2MB audio")
        return original_post(self, url, **kwargs)

    monkeypatch.setattr(main_module.httpx.Client, "post", forbidden_post)

    oversize_payload = b"RIFF" + (b"\x00" * (2 * 1024 * 1024 + 100))
    resp = client.post(
        "/api/voice",
        files={"audio": ("too_big.wav", oversize_payload, "audio/wav")},
    )
    assert resp.status_code == 413
    assert "2 MB" in resp.json()["detail"]
    assert gradium_called is False


def test_qontext_19_missing_key_or_gradium_failure_text_fallback_and_key_never_leaked(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """
    Verify QONTEXT-19:
    - Missing GRADIUM_API_KEY -> text fallback with visible notice on both /api/voice and /api/voice/tts.
    - Gradium failure -> text fallback with visible notice.
    - Per-IP voice rate limit (10 voice turns/min) -> 11th call returns 429.
    - GRADIUM_API_KEY never appears in any response or log line.
    """
    # 1. Missing key fallback on /api/voice/tts and /api/voice
    monkeypatch.delenv("GRADIUM_API_KEY", raising=False)

    tts_no_key = client.post("/api/voice/tts", json={"text": "Calm authority in every release."})
    assert tts_no_key.status_code == 200
    tts_no_key_data = tts_no_key.json()
    assert tts_no_key_data["fallback"] is True
    assert tts_no_key_data["audio"] is None
    assert tts_no_key_data["notice"]
    assert "Text-only fallback" in tts_no_key_data["notice"]

    voice_no_key = client.post(
        "/api/voice",
        files={"audio": ("draft.wav", b"RIFF1234WAVE", "audio/wav")},
        data={"transcript_fallback": "Unleash revolutionary magic in your workflow!"},
    )
    assert voice_no_key.status_code == 200
    voice_no_key_data = voice_no_key.json()
    assert voice_no_key_data["fallback"] is True
    assert voice_no_key_data["audio"] is None
    assert voice_no_key_data["notice"]
    assert voice_no_key_data["transcript"] == "Unleash revolutionary magic in your workflow!"
    assert voice_no_key_data["check"]["passed"] is False
    assert voice_no_key_data["reply_text"]

    # 2. Gradium runtime failure -> graceful text fallback and key NEVER logged or returned
    secret_key = "gd_super_secret_never_leak_key_88421"
    monkeypatch.setenv("GRADIUM_API_KEY", secret_key)
    original_post = main_module.httpx.Client.post

    def failing_gradium_post(self: Any, url: str, **kwargs: Any) -> Any:
        if "gradium.ai" in str(url):
            raise main_module.httpx.HTTPError("Upstream connection error for request")
        return original_post(self, url, **kwargs)

    monkeypatch.setattr(main_module.httpx.Client, "post", failing_gradium_post)

    with caplog.at_level("DEBUG"):
        fail_voice = client.post(
            "/api/voice",
            files={"audio": ("draft.wav", b"RIFF1234WAVE", "audio/wav")},
            data={"transcript_fallback": "Taste is the differentiator when anyone can generate volume."},
        )
        assert fail_voice.status_code == 200
        fail_data = fail_voice.json()
        assert fail_data["fallback"] is True
        assert fail_data["audio"] is None
        assert fail_data["notice"]
        assert fail_data["check"]["passed"] is True

        brand_info = client.get("/api/brand")
        catalog_info = client.get("/api/voice/catalog")

    # Ensure the secret key NEVER appears in any response body or log line
    for resp_obj in (fail_voice, brand_info, catalog_info):
        assert secret_key not in resp_obj.text
    for record in caplog.records:
        assert secret_key not in record.getMessage()

    # 3. Per-IP voice rate limit: 10 voice turns/min allowed; 11th returns 429
    main_module.reset_rate_limits_and_cache()
    for i in range(10):
        r = client.post("/api/voice/tts", json={"text": f"Voice turn {i}"})
        assert r.status_code == 200
    r_11 = client.post("/api/voice/tts", json={"text": "Voice turn 11"})
    assert r_11.status_code == 429
    v_11 = client.post("/api/voice", files={"audio": ("draft.wav", b"RIFF1234WAVE", "audio/wav")})
    assert v_11.status_code == 429


def test_qontext_19_gradium_sdk_client_mocked_stt_and_tts(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify QONTEXT-19 also works seamlessly when GradiumClient.stt and GradiumClient.tts
    from gradium==0.6.5 are mocked directly.
    """
    monkeypatch.setenv("GRADIUM_API_KEY", "gd_sdk_mock_key")
    sdk_tts_calls: list[dict[str, Any]] = []
    fake_sdk_wav = b"RIFF_SDK_WAV_AUDIO"

    async def mock_sdk_stt(self: Any, setup: dict[str, Any], audio: bytes, sample_rate: Any = None) -> Any:
        class DummySTTRes:
            text = "Codify typographic hierarchy and token rules so every agent ships on-brand on the first pass."

        return DummySTTRes()

    async def mock_sdk_tts(self: Any, setup: dict[str, Any], text: str) -> Any:
        sdk_tts_calls.append({"setup": setup, "text": text})

        class DummyTTSRes:
            raw_data = fake_sdk_wav

        return DummyTTSRes()

    monkeypatch.setattr(main_module.gradium.client.GradiumClient, "stt", mock_sdk_stt)
    monkeypatch.setattr(main_module.gradium.client.GradiumClient, "tts", mock_sdk_tts)

    resp = client.post(
        "/api/voice",
        files={"audio": ("clean_pitch.wav", b"RIFF1234WAVE", "audio/wav")},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["transcript"] == "Codify typographic hierarchy and token rules so every agent ships on-brand on the first pass."
    assert data["check"]["passed"] is True
    assert data["check"]["score"] == 100
    assert len(sdk_tts_calls) == 1
    assert sdk_tts_calls[0]["text"] == data["reply_text"]
    assert data["audio"] == base64.b64encode(fake_sdk_wav).decode("ascii")


def test_qontext_20_print_proofing_booth_design_spec(client: TestClient) -> None:
    """
    Verify QONTEXT-20 Print Proofing Booth Design Spec:
    - Palette custom properties defined once on :root (#e4e4e3, #ffffff, #000000, #444444, #c4c4c2,
      #c4006a, #ec008c, #00678a, #00aeef, #ffd900, #006b39) and used exclusively across CSS & HTML.
    - Archivo loaded from Google Fonts with display=swap and system fallbacks.
    - Display headings: font-stretch 125%, weight 850, letter-spacing -0.025em, line-height 0.94.
    - Section headings: stretch 118%, weight 750, line-height 1.1. Body line-height 1.5.
    - Fluid root size with clamp, 2px radius (0.125rem), 2px solid ink borders, 44px (2.75rem) min control height,
      3px focus ring (0.1875rem), prefers-reduced-motion, and no horizontal overflow at 390px phone width.
    """
    import re

    css_resp = client.get("/static/styles.css")
    assert css_resp.status_code == 200
    css = css_resp.text

    html_resp = client.get("/")
    assert html_resp.status_code == 200
    html_text = html_resp.text

    js_resp = client.get("/static/app.js")
    assert js_resp.status_code == 200
    js_text = js_resp.text

    # 1. Verify :root defines the exact print proofing booth palette in one place
    root_match = re.search(r":root\s*\{([^}]+)\}", css)
    assert root_match, "Expected :root block in styles.css"
    root_block = root_match.group(1).lower()

    expected_tokens = {
        "--booth": "#e4e4e3",
        "--sheet": "#ffffff",
        "--ink": "#000000",
        "--graphite": "#444444",
        "--hair": "#c4c4c2",
        "--magenta": "#c4006a",
        "--magenta-bright": "#ec008c",
        "--cyan": "#00678a",
        "--cyan-bright": "#00aeef",
        "--yellow": "#ffd900",
        "--pass": "#006b39",
    }
    for token_name, hex_val in expected_tokens.items():
        assert token_name in root_block, f"Missing token {token_name} in :root"
        assert hex_val in root_block, f"Missing hex {hex_val} for {token_name} in :root"

    # 2. Verify NO raw hex colors or rgb/hsl exist outside :root in styles.css
    css_without_root = css[: root_match.start()] + css[root_match.end() :]
    raw_hex_outside_root = re.findall(r"#[0-9a-fA-F]{3,8}\b", css_without_root)
    assert raw_hex_outside_root == [], f"Found raw hex colors outside :root: {raw_hex_outside_root}"
    assert "rgb(" not in css_without_root.lower()
    assert "rgba(" not in css_without_root.lower()

    # Verify index.html uses only the design tokens (no legacy hex classes)
    raw_hex_in_html = re.findall(r"#[0-9a-fA-F]{3,8}\b", html_text)
    assert raw_hex_in_html == [], f"Found raw hex colors in index.html: {raw_hex_in_html}"

    # 3. Verify Google Fonts Archivo with display=swap and system fallbacks
    assert "fonts.googleapis.com" in html_text
    assert "Archivo" in html_text
    assert "display=swap" in html_text
    assert "'Archivo'" in css
    assert "system-ui" in css

    # 4. Verify Typography spec (Display 125% / 850 / -0.025em / 0.94, Section 118% / 750 / 1.1, Body 1.5)
    assert "font-stretch: 125%" in css
    assert "font-weight: 850" in css
    assert "letter-spacing: -0.025em" in css
    assert "line-height: 0.94" in css
    assert "font-stretch: 118%" in css
    assert "font-weight: 750" in css
    assert "line-height: 1.1" in css
    assert "line-height: 1.5" in css

    # 5. Verify Fluid root size (clamp), 2px radius (0.125rem), 2px solid ink borders, 44px (2.75rem) controls,
    #    3px focus ring (0.1875rem), prefers-reduced-motion, and mobile 16px (1rem) gutters without horizontal scroll
    assert "clamp(" in css
    assert "0.125rem" in css  # 2px radius and 2px border
    assert "2.75rem" in css   # 44px min button/control height
    assert "0.1875rem solid var(--action-color)" in css  # 3px focus ring
    assert "prefers-reduced-motion: reduce" in css
    assert "overflow-x: hidden" in css

    # 6. Verify Proof Marks in app.js (magenta violation marks, pass green, yellow highlighter on offending text)
    assert "proof-mark-violation" in js_text
    assert "proof-mark-pass" in js_text
    assert "proof-highlighter" in js_text


def test_qontext_6_mcp_jsonrpc_tools_list_and_calls_and_api_brand_skill_md(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify QONTEXT-6:
    - GET /api/brand/skill.md returns the downloadable brand skill markdown with frontmatter and Content-Disposition.
    - POST /mcp JSON-RPC endpoint handles initialize, tools/list, and tools/call for:
      * get_brand_context
      * get_tokens
      * check_output (returning the exact same compliance result as POST /api/check).
    """
    # 1. GET /api/brand/skill.md returns downloadable skill markdown
    skill_resp = client.get("/api/brand/skill.md")
    assert skill_resp.status_code == 200
    assert "text/markdown" in skill_resp.headers.get("content-type", "")
    assert "qontext-skill.md" in skill_resp.headers.get("content-disposition", "")
    skill_md = skill_resp.text
    assert "name: qontext-brand-system" in skill_md
    assert "brand_skill_md: GET /api/brand/skill.md" in skill_md
    assert "mcp: POST /mcp" in skill_md
    assert "get_brand_context" in skill_md
    assert "get_tokens" in skill_md
    assert "check_output" in skill_md
    assert skill_md == client.get("/skill.md").text

    # 2. GET /mcp discovery endpoint lists tools
    mcp_get = client.get("/mcp")
    assert mcp_get.status_code == 200
    assert mcp_get.json()["endpoint"] == "/mcp"
    assert mcp_get.json()["skill_endpoint"] == "/api/brand/skill.md"
    assert [t["name"] for t in mcp_get.json()["tools"]] == [
        "get_brand_context",
        "get_tokens",
        "check_output",
    ]

    # 3. POST /mcp initialize handshake
    init_rpc = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "pytest-agent", "version": "1.0.0"},
            },
        },
    )
    assert init_rpc.status_code == 200
    init_body = init_rpc.json()
    assert init_body["jsonrpc"] == "2.0"
    assert init_body["id"] == 1
    assert init_body["result"]["protocolVersion"] == "2024-11-05"
    assert init_body["result"]["serverInfo"]["name"] == "qontext-brand-mcp"
    assert "tools" in init_body["result"]["capabilities"]

    # Notification notifications/initialized returns 202 Accepted with no body
    notif_rpc = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    assert notif_rpc.status_code == 202

    # 4. POST /mcp tools/list returns get_brand_context, get_tokens, check_output
    list_rpc = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": "list-1", "method": "tools/list", "params": {}},
    )
    assert list_rpc.status_code == 200
    list_body = list_rpc.json()
    assert list_body["jsonrpc"] == "2.0"
    assert list_body["id"] == "list-1"
    tools = list_body["result"]["tools"]
    tool_names = [t["name"] for t in tools]
    assert tool_names == ["get_brand_context", "get_tokens", "check_output"]
    for t in tools:
        assert t.get("description")
        assert t.get("inputSchema", {}).get("type") == "object"

    # 5. POST /mcp tools/call -> get_brand_context (full and filtered by section)
    ctx_rpc = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "get_brand_context", "arguments": {}},
        },
    )
    assert ctx_rpc.status_code == 200
    ctx_result = ctx_rpc.json()["result"]
    assert ctx_result["isError"] is False
    parsed_ctx = json.loads(ctx_result["content"][0]["text"])
    assert parsed_ctx["company_name"] == "Qontext"
    assert len(parsed_ctx["logos"]) >= 1
    assert len(parsed_ctx["colors"]) >= 1
    assert len(parsed_ctx["typography"]) >= 1
    assert len(parsed_ctx["voice"]) >= 1
    assert len(parsed_ctx["examples"]) >= 1
    assert len(parsed_ctx["rules"]) >= 1
    assert "name: qontext-brand-system" in parsed_ctx["skill_md"]

    # Section-filtered get_brand_context
    ctx_sec_rpc = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "get_brand_context", "arguments": {"section": "voice"}},
        },
    )
    assert ctx_sec_rpc.status_code == 200
    sec_payload = ctx_sec_rpc.json()["result"]["structuredContent"]
    assert sec_payload["section"] == "voice"
    assert len(sec_payload["items"]) >= 1

    # 6. POST /mcp tools/call -> get_tokens
    tokens_rpc = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "get_tokens", "arguments": {"category": "all"}},
        },
    )
    assert tokens_rpc.status_code == 200
    tokens_res = tokens_rpc.json()["result"]
    assert tokens_res["isError"] is False
    tokens_data = json.loads(tokens_res["content"][0]["text"])
    assert "--brand-obsidian-ink" in tokens_data["colors"]
    assert "--font-display-headlines" in tokens_data["typography"]
    assert ":root {" in tokens_data["css_variables"]

    # Category-specific get_tokens ('colors')
    colors_only_rpc = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "get_tokens", "arguments": {"category": "colors"}},
        },
    )
    assert colors_only_rpc.status_code == 200
    colors_only_data = colors_only_rpc.json()["result"]["structuredContent"]
    assert "--brand-obsidian-ink" in colors_only_data["colors"]
    assert "typography" not in colors_only_data

    # 7. POST /mcp tools/call -> check_output matches POST /api/check
    drifted_sample = (
        '<div style="color: #FF00FF; font-family: Comic Sans MS;">'
        "<h1>UNLEASH REVOLUTIONARY MAGIC!</h1>"
        "<p>Maybe we sort of think our intuitive platform is better.</p>"
        "</div>"
    )
    api_check_resp = client.post(
        "/api/check",
        json={"content": drifted_sample, "format": "html", "context": "Hero banner"},
    )
    assert api_check_resp.status_code == 200
    expected_check = api_check_resp.json()

    mcp_check_rpc = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "check_output",
                "arguments": {"content": drifted_sample, "format": "html", "context": "Hero banner"},
            },
        },
    )
    assert mcp_check_rpc.status_code == 200
    mcp_check_res = mcp_check_rpc.json()["result"]
    assert mcp_check_res["isError"] is False
    mcp_check_parsed = json.loads(mcp_check_res["content"][0]["text"])
    assert mcp_check_parsed == expected_check
    assert mcp_check_res["structuredContent"] == expected_check
    assert mcp_check_res["passed"] == expected_check["passed"]
    assert mcp_check_res["score"] == expected_check["score"]
    assert mcp_check_res["measured_violations"] == expected_check["measured_violations"]
    assert mcp_check_res["judgement_violations"] == expected_check["judgement_violations"]
    assert mcp_check_res["fixed_content"] == expected_check["fixed_content"]

    # Also verify check_output with mocked Gemini matches POST /api/check
    monkeypatch.setenv("GEMINI_API_KEY", "test-fake-gemini-key")

    class DummyMCPGeminiCheckResp:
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
                                            "judgement_violations": [
                                                {
                                                    "category": "Voice Alignment",
                                                    "rule": "Architectural Clarity",
                                                    "severity": "warning",
                                                    "excerpt": "cool stuff",
                                                    "message": "Too casual for Qontext.",
                                                    "fix": "Use concrete design-system terminology.",
                                                    "replacement": "verifiable tokens",
                                                    "confidence": 0.91,
                                                    "needs_human_review": False,
                                                }
                                            ],
                                            "fixed_content": "Codify verifiable tokens for every agent.",
                                            "summary": "1 judgement call refined via Gemini.",
                                        }
                                    )
                                }
                            ]
                        }
                    }
                ]
            }

    original_post = main_module.httpx.Client.post

    def mock_gemini_post(self: Any, url: str, **kwargs: Any) -> Any:
        if "generativelanguage.googleapis.com" in str(url):
            return DummyMCPGeminiCheckResp()
        return original_post(self, url, **kwargs)

    monkeypatch.setattr(main_module.httpx.Client, "post", mock_gemini_post)

    api_gemini_check = client.post("/api/check", json={"content": "We build cool stuff"}).json()
    mcp_gemini_check = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "check_output", "arguments": {"content": "We build cool stuff"}},
        },
    ).json()["result"]["structuredContent"]
    assert mcp_gemini_check == api_gemini_check
    assert mcp_gemini_check["source"] == "gemini"

    # 8. Error handling on /mcp (unknown method, unknown tool, invalid arguments, parse error)
    unknown_method = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 8, "method": "nonexistent/method"},
    )
    assert unknown_method.status_code == 200
    assert unknown_method.json()["error"]["code"] == -32601

    unknown_tool = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {"name": "unknown_tool", "arguments": {}},
        },
    )
    assert unknown_tool.status_code == 200
    assert unknown_tool.json()["error"]["code"] == -32602

    bad_tool_args = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "check_output", "arguments": {"content": "   "}},
        },
    )
    assert bad_tool_args.status_code == 200
    assert bad_tool_args.json()["error"]["code"] == -32602

    invalid_json = client.post(
        "/mcp",
        content=b"{broken json",
        headers={"Content-Type": "application/json"},
    )
    assert invalid_json.status_code == 200
    assert invalid_json.json()["error"]["code"] == -32700


def test_qontext_7_brand_in_action_demo_heuristic_and_mocked_gemini_and_ui_elements(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify QONTEXT-7:
    - Landing page includes the 'Brand in Action Demo' tab (`data-section-tab="demo"`, `#section-demo`),
      header counter 'Off-brand issues fixed' (`#issuesFixedCounterBadge`, `#issuesFixedCountValue`),
      and the short pricing hypothesis (`#section-pricing`).
    - POST /api/demo/launch-post (and /api/demo/brand-in-action) generates an on-brand launch post
      from exported context (`skill.md` & `brand.json`), runs it plus a deliberately off-brand version
      through /api/check compliance logic, and returns side-by-side scores (e.g. ~59 -> 90+) and fixes
      in one click in under 30s on the Qontext preset without a Gemini key via heuristics.
    - Also verifies Gemini-backed generation when GEMINI_API_KEY is set and mocked.
    """
    # 1. Verify UI elements on GET /
    index_resp = client.get("/")
    assert index_resp.status_code == 200
    html_text = index_resp.text
    assert 'data-section-tab="demo"' in html_text
    assert 'id="section-demo"' in html_text
    assert "Off-brand issues fixed" in html_text
    assert 'id="issuesFixedCounterBadge"' in html_text
    assert 'id="issuesFixedCountValue"' in html_text
    assert 'id="runBrandInActionDemoBtn"' in html_text
    assert 'id="section-pricing"' in html_text
    assert "Pricing Hypothesis" in html_text

    # 2. Run one-click demo on Qontext preset without a Gemini key (heuristics)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    demo_resp = client.post("/api/demo/launch-post", json={"format": "copy"})
    assert demo_resp.status_code == 200
    demo_data = demo_resp.json()

    assert demo_data["company_name"] == "Qontext"
    assert demo_data["source"] == "heuristic"
    assert demo_data["elapsed_ms"] < 30000  # well under 30s

    # Exported context summary is populated from /api/brand/skill.md and /brand.json
    ctx_summary = demo_data["exported_context_summary"]
    assert ctx_summary["company_name"] == "Qontext"
    assert ctx_summary["skill_endpoint"] == "/api/brand/skill.md"
    assert len(ctx_summary["color_tokens"]) >= 1
    assert len(ctx_summary["typography_tokens"]) >= 1
    assert len(ctx_summary["voice_pillars"]) >= 1
    assert "name: qontext-brand-system" in ctx_summary["skill_md_excerpt"]

    # Off-brand draft has violations and lower score; On-brand and fixed versions score >= 90
    off_b = demo_data["off_brand"]
    on_b = demo_data["on_brand"]
    fixed_b = demo_data["fixed"]
    comp = demo_data["comparison"]

    assert off_b["passed"] is False
    assert off_b["score"] < 80
    assert len(off_b["violations"]) >= 2
    assert len(off_b["measured_violations"]) >= 1
    assert len(off_b["judgement_violations"]) >= 1

    assert on_b["score"] >= 90
    assert on_b["passed"] is True
    assert fixed_b["score"] >= 90
    assert comp["score_before"] == off_b["score"]
    assert comp["score_after"] >= 90
    assert comp["score_delta"] > 0
    assert comp["issues_fixed_count"] >= 2

    # Verify the on-brand and off-brand results match direct POST /api/check evaluations
    direct_on_check = client.post("/api/check", json={"content": on_b["content"], "format": "copy"}).json()
    direct_off_check = client.post("/api/check", json={"content": off_b["content"], "format": "copy"}).json()
    assert on_b["score"] == direct_on_check["score"]
    assert off_b["score"] == direct_off_check["score"]

    # 3. Also test HTML format mode and alias endpoint /api/demo/brand-in-action
    html_demo_resp = client.post("/api/demo/brand-in-action", json={"format": "html", "topic": "MCP token server"})
    assert html_demo_resp.status_code == 200
    html_demo = html_demo_resp.json()
    assert html_demo["format"] == "html"
    assert html_demo["off_brand"]["score"] < 80
    assert html_demo["on_brand"]["score"] >= 90
    assert html_demo["comparison"]["issues_fixed_count"] >= 2

    # 4. Test with mocked Gemini key
    monkeypatch.setenv("GEMINI_API_KEY", "test-fake-gemini-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")

    class DummyGeminiDemoResp:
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
                                            "on_brand_post": (
                                                "Qontext 2.0 ships live MCP brand tokens.\n\n"
                                                "Codify typographic hierarchy and colour rules so every agent ships on-brand on the first pass."
                                            ),
                                            "off_brand_post": (
                                                "UNLEASH WAITLIST ACCESS FOR QONTEXT!\n\n"
                                                "We sort of built a revolutionary update to help teams ship faster."
                                            ),
                                            "judgement_violations": [],
                                        }
                                    )
                                }
                            ]
                        }
                    }
                ]
            }

    original_post = main_module.httpx.Client.post

    def mock_gemini_post(self: Any, url: str, **kwargs: Any) -> Any:
        if "generativelanguage.googleapis.com" in str(url):
            assert kwargs["headers"]["x-goog-api-key"] == "test-fake-gemini-key"
            return DummyGeminiDemoResp()
        return original_post(self, url, **kwargs)

    monkeypatch.setattr(main_module.httpx.Client, "post", mock_gemini_post)

    gemini_demo_resp = client.post("/api/demo/launch-post", json={"format": "copy"})
    assert gemini_demo_resp.status_code == 200
    gemini_demo = gemini_demo_resp.json()
    assert gemini_demo["source"] == "gemini"
    assert gemini_demo["on_brand"]["score"] >= 90
    assert gemini_demo["off_brand"]["score"] < 80
    assert gemini_demo["comparison"]["issues_fixed_count"] >= 2


def test_qontext_11_seed_qontext_on_load_reset_dropdown_sync_and_accept_all_route(
    client: TestClient, isolated_state_file: Path
) -> None:
    """
    Verify QONTEXT-11:
    1. Fresh load shows H1 'Qontext' in GET / and seeds Qontext's own brand (id='qontext-ai', company_name='Qontext') on startup.
    2. If state file contains a legacy loopback/junk '127' brand synthesized from 127.0.0.1, load_brand_state()
       auto-reseeds the Qontext preset so fresh loads never show '127'.
    3. Preset dropdown syncs with the active brand in app.js (syncPresetSelectWithBrand) and POST /api/brand/reset
       restores the Qontext preset.
    4. Fixed routes (especially POST /api/brand/accept-all) are registered above /api/brand/{section} and return 200
       (both with empty body and with JSON payload).
    """
    import re

    # 1. Fresh load HTML has H1 'Qontext' and GET /api/brand seeds Qontext preset
    html_resp = client.get("/")
    assert html_resp.status_code == 200
    h1_match = re.search(r'<h1[^>]*id="brandCompanyName"[^>]*>\s*Qontext\s*</h1>', html_resp.text)
    assert h1_match is not None, "Expected fresh load index.html to render H1 'Qontext'"

    brand_resp = client.get("/api/brand")
    assert brand_resp.status_code == 200
    brand = brand_resp.json()["brand"]
    assert brand["id"] == "qontext-ai"
    assert brand["company_name"] == "Qontext"
    assert brand["url"] == "https://qontext.ai"

    # 2. Legacy junk '127' state synthesized from 127.0.0.1 is auto-reseeded to Qontext on load
    junk_127_state = {
        "id": "127-0-0-1",
        "url": "http://127.0.0.1:3101/",
        "company_name": "127",
        "tagline": "Synthesized from 127.0.0.1",
        "summary": "Junk loopback brand",
        "logos": [],
        "colors": [],
        "typography": [],
        "voice": [],
        "examples": [],
        "rules": [],
    }
    isolated_state_file.write_text(json.dumps(junk_127_state), encoding="utf-8")

    reseeded_resp = client.get("/api/brand")
    assert reseeded_resp.status_code == 200
    reseeded_brand = reseeded_resp.json()["brand"]
    assert reseeded_brand["company_name"] == "Qontext"
    assert reseeded_brand["id"] == "qontext-ai"
    assert reseeded_brand["url"] == "https://qontext.ai"

    # 3. Switching to another preset and calling POST /api/brand/reset restores Qontext preset
    linear_resp = client.post("/api/presets/linear-app/load")
    assert linear_resp.status_code == 200
    assert linear_resp.json()["brand"]["id"] == "linear-app"
    assert linear_resp.json()["brand"]["company_name"] == "Linear"

    reset_resp = client.post("/api/brand/reset")
    assert reset_resp.status_code == 200
    reset_brand = reset_resp.json()["brand"]
    assert reset_brand["id"] == "qontext-ai"
    assert reset_brand["company_name"] == "Qontext"

    # Verify frontend JS keeps #presetSelect synced with brand state
    js_resp = client.get("/static/app.js")
    assert js_resp.status_code == 200
    assert "syncPresetSelectWithBrand" in js_resp.text
    assert 'presetSelect.value = matchedId' in js_resp.text

    # 4. POST /api/brand/accept-all returns 200 (never captured by /api/brand/{section} returning 400)
    # Test with no body, empty JSON body, and section-scoped body
    accept_no_body = client.post("/api/brand/accept-all")
    assert accept_no_body.status_code == 200
    for sec in ("logos", "colors", "typography", "voice", "examples", "rules"):
        assert all(item["status"] == "accepted" for item in accept_no_body.json()["brand"][sec])

    # Reset so some items are 'proposed' again, then test with JSON body
    client.post("/api/brand/reset")
    accept_sec = client.post("/api/brand/accept-all", json={"section": "colors"})
    assert accept_sec.status_code == 200
    assert all(item["status"] == "accepted" for item in accept_sec.json()["brand"]["colors"])

    accept_all_json = client.post("/api/brand/accept-all", json={})
    assert accept_all_json.status_code == 200
    for sec in ("logos", "colors", "typography", "voice", "examples", "rules"):
        assert all(item["status"] == "accepted" for item in accept_all_json.json()["brand"][sec])


def test_qontext_12_stream_onboarding_steps_live_and_truthful_gemini_vs_heuristic_labels(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify QONTEXT-12:
    - Clear the trace on submit and append steps live (Fetching DOM -> Found N colours -> Asking Gemini -> Drafting voice -> Done).
    - Fade sections in (.section-fade-in, .trace-step-fade-in).
    - Label GEMINI vs HEURISTIC truthfully across both the header engine badge and brand source badge.
    - Done when >= 4 trace lines appear progressively for stripe.com.
    """
    # 1. Verify frontend HTML, CSS, and JS wiring for live trace streaming, fade-in, and truthful source labels
    html_resp = client.get("/")
    assert html_resp.status_code == 200
    assert "Engine: Heuristic (Set GEMINI_API_KEY for Gemini)" in html_resp.text

    css_resp = client.get("/static/styles.css")
    assert css_resp.status_code == 200
    assert ".trace-step-fade-in" in css_resp.text
    assert ".section-fade-in" in css_resp.text

    js_resp = client.get("/static/app.js")
    assert js_resp.status_code == 200
    js_code = js_resp.text
    assert "clearAgentStepsLog" in js_code
    assert "appendAgentStepLine" in js_code
    assert "animateSectionsFadeIn" in js_code
    assert "updateSourceAndEngineLabels" in js_code
    assert "/api/onboard/url/stream" in js_code
    assert "SOURCE: GEMINI" in js_code
    assert "SOURCE: HEURISTIC" in js_code

    # 2. Stream onboarding for stripe.com in heuristic mode (no GEMINI_API_KEY)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with client.stream(
        "POST",
        "/api/onboard/url/stream",
        json={"url": "stripe.com", "fetch_live": False},
    ) as stream_resp:
        assert stream_resp.status_code == 200
        assert "text/event-stream" in stream_resp.headers.get("content-type", "")
        sse_events: list[dict[str, Any]] = []
        for raw_line in stream_resp.iter_lines():
            line = raw_line.strip()
            if line.startswith("data:"):
                sse_events.append(json.loads(line[5:].strip()))

    step_events = [e for e in sse_events if e.get("event") == "step"]
    complete_events = [e for e in sse_events if e.get("event") == "complete"]
    assert len(step_events) >= 5  # >= 4 progressive trace lines for stripe.com
    assert len(complete_events) == 1

    step_texts = [e["step"] for e in step_events]
    assert any("Fetching DOM" in s and "https://stripe.com" in s for s in step_texts)
    assert any("Found " in s and "colours" in s for s in step_texts)
    assert any("Heuristic Engine" in s for s in step_texts)
    assert any("Drafting voice" in s for s in step_texts)
    assert any("Done" in s for s in step_texts)

    heuristic_payload = complete_events[0]["data"]
    assert heuristic_payload["source"] == "heuristic"
    assert heuristic_payload["gemini_configured"] is False
    assert heuristic_payload["brand"]["onboarding_source"] == "heuristic"
    assert len(heuristic_payload["steps"]) >= 5

    # 3. Stream onboarding for stripe.com with GEMINI_API_KEY configured and Gemini mocked
    main_module.reset_rate_limits_and_cache()
    monkeypatch.setenv("GEMINI_API_KEY", "test-fake-gemini-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")

    stripe_html = """
    <html>
      <head>
        <title>Stripe | Financial Infrastructure for the Internet</title>
        <meta name="description" content="Financial infrastructure platform for ambitious businesses." />
        <style>
          body { font-family: 'sohne-var', 'Inter', sans-serif; color: #0A2540; background: #F6F9FC; }
          .accent { color: #635BFF; background: #00D4B6; }
        </style>
      </head>
      <body>
        <h1>Financial infrastructure to grow your revenue</h1>
      </body>
    </html>
    """

    class DummyStripeHtmlResp:
        status_code = 200
        text = stripe_html
        headers: dict[str, str] = {}

    monkeypatch.setattr(
        main_module.socket,
        "getaddrinfo",
        lambda host, port, proto=0: [
            (main_module.socket.AF_INET, main_module.socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))
        ],
    )
    monkeypatch.setattr(main_module.httpx.Client, "get", lambda self, url, **kw: DummyStripeHtmlResp())

    mock_gemini_stripe = {
        "company_name": "Stripe",
        "tagline": "Financial infrastructure for the internet.",
        "summary": "Crisp editorial authority anchored by deep navy (#0A2540) and Stripe blurple (#635BFF).",
        "colors": [
            {
                "name": "Stripe Blurple",
                "hex": "#635BFF",
                "role": "Primary Brand Accent",
                "usage": "Primary CTAs and active highlights.",
                "agent_guidance": "Bind to --brand-stripe-blurple for focal triggers.",
                "confidence": 0.99,
            },
            {
                "name": "Deep Slate Navy",
                "hex": "#0A2540",
                "role": "Primary Ink",
                "usage": "Headlines and dark containers.",
                "agent_guidance": "Use for all H1/H2 headings on light surfaces.",
                "confidence": 0.98,
            },
        ],
        "typography": [
            {
                "role": "Display & Headlines",
                "family": "Söhne",
                "fallback": "Inter, system-ui, sans-serif",
                "weight": "600 / 700",
                "scale": "3rem / 1.08 line-height / -0.025em tracking",
                "usage": "Hero and section headlines.",
                "agent_guidance": "Set headlines in sentence case with -0.025em tracking.",
            }
        ],
        "voice": [
            {
                "pillar": "Rigorous & Developer-First",
                "description": "Explain complex financial primitives with crisp technical precision.",
                "example": "Accept payments globally with a single deterministic API integration.",
                "agent_guidance": "Lead with concrete API mechanisms and measurable reliability.",
            }
        ],
        "rules": [
            {
                "category": "Tone of Voice",
                "do": "State capabilities with exact API primitives and reliability metrics.",
                "dont": "Never use exclamation marks or vague hype buzzwords.",
                "agent_guidance": "Verify zero exclamation points before emitting copy.",
            }
        ],
    }

    class DummyGeminiStripeResp:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {
                "candidates": [
                    {"content": {"parts": [{"text": json.dumps(mock_gemini_stripe)}]}}
                ]
            }

    original_post = main_module.httpx.Client.post

    def mock_gemini_post(self: Any, url: str, **kwargs: Any) -> Any:
        if "generativelanguage.googleapis.com" in str(url):
            return DummyGeminiStripeResp()
        return original_post(self, url, **kwargs)

    monkeypatch.setattr(main_module.httpx.Client, "post", mock_gemini_post)

    with client.stream(
        "POST",
        "/api/onboard/url/stream",
        json={"url": "stripe.com", "fetch_live": True},
    ) as gemini_stream_resp:
        assert gemini_stream_resp.status_code == 200
        gemini_sse_events: list[dict[str, Any]] = []
        for raw_line in gemini_stream_resp.iter_lines():
            line = raw_line.strip()
            if line.startswith("data:"):
                gemini_sse_events.append(json.loads(line[5:].strip()))

    g_step_events = [e for e in gemini_sse_events if e.get("event") == "step"]
    g_complete_events = [e for e in gemini_sse_events if e.get("event") == "complete"]
    assert len(g_step_events) >= 5  # >= 4 trace lines progressively for stripe.com
    assert len(g_complete_events) == 1

    g_steps = [e["step"] for e in g_step_events]
    assert "Fetching DOM" in g_steps[0] and "https://stripe.com" in g_steps[0]
    assert "Found 4 colours" in g_steps[1]
    assert "Asking Gemini" in g_steps[2]
    assert "Drafting voice" in g_steps[3]
    assert "Done" in g_steps[-1]

    g_payload = g_complete_events[0]["data"]
    assert g_payload["source"] == "gemini"
    assert g_payload["gemini_configured"] is True
    assert g_payload["gemini_model"] == "gemini-3.8-flash"
    assert g_payload["brand"]["onboarding_source"] == "gemini"
    assert g_payload["steps"] == g_steps

    # 4. Also verify blocked SSRF URL returns 422 on /api/onboard/url/stream
    bad_stream = client.post("/api/onboard/url/stream", json={"url": "http://127.0.0.1:8000/", "fetch_live": True})
    assert bad_stream.status_code == 422


def test_qontext_15_gemini_404_logs_status_and_exception_without_key_and_shows_heuristic_badge(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """
    Verify QONTEXT-15:
    - Bare 'except Exception: return None' is replaced with structured logging of HTTP status
      and exception class (never headers or GEMINI_API_KEY).
    - A mocked Gemini 404 produces a log line with status 404 and exception class without the key,
      and returns a heuristic source badge ('heuristic').
    """
    secret_gemini_key = "AIzaSySecretKeyNeverLogMe987654321"
    monkeypatch.setenv("GEMINI_API_KEY", secret_gemini_key)
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")

    original_post = main_module.httpx.Client.post

    def mock_gemini_404_post(self: Any, url: str, **kwargs: Any) -> Any:
        if "generativelanguage.googleapis.com" in str(url):
            req = main_module.httpx.Request("POST", str(url), headers=kwargs.get("headers"))
            resp = main_module.httpx.Response(
                404,
                request=req,
                json={"error": {"code": 404, "message": f"Model not found (key={secret_gemini_key})"}},
            )
            return resp
        return original_post(self, url, **kwargs)

    monkeypatch.setattr(main_module.httpx.Client, "post", mock_gemini_404_post)

    with caplog.at_level("WARNING", logger="qontext"):
        onboard_resp = client.post(
            "/api/onboard/url",
            json={"url": "https://stripe.com", "fetch_live": False},
        )

    assert onboard_resp.status_code == 200
    data = onboard_resp.json()

    # Shows heuristic source & badge when Gemini fails with 404
    assert data["source"] == "heuristic"
    assert data["source_badge"] == "heuristic"
    assert data["brand"]["onboarding_source"] == "heuristic"
    assert data["brand"]["source_badge"] == "heuristic"
    assert data["proposal"]["onboarding_source"] == "heuristic"
    assert data["proposal"]["source_badge"] == "heuristic"

    # Log line records HTTP 404 and exception class (HTTPStatusError), and NEVER contains the API key or header name
    qontext_logs = [rec.getMessage() for rec in caplog.records if rec.name == "qontext"]
    assert len(qontext_logs) >= 1
    matching_404_logs = [
        msg for msg in qontext_logs if "404" in msg and "HTTPStatusError" in msg
    ]
    assert len(matching_404_logs) >= 1, f"Expected log with 404 and HTTPStatusError, got: {qontext_logs}"
    for rec in caplog.records:
        msg = rec.getMessage()
        assert secret_gemini_key not in msg
        assert "x-goog-api-key" not in msg.lower()
    assert secret_gemini_key not in onboard_resp.text

    # Also verify guidance enhancement, brand check, and demo launch post log 404 + exception class without key
    caplog.clear()
    main_module.reset_rate_limits_and_cache()
    with caplog.at_level("WARNING", logger="qontext"):
        g_resp = client.post(
            "/api/brand/guidance/enhance",
            json={"section": "colors", "item_id": "col-1"},
        )
        c_resp = client.post(
            "/api/check",
            json={"content": "Taste codified for every agent you run."},
        )
        d_resp = client.post(
            "/api/demo/launch-post",
            json={"format": "copy"},
        )

    assert g_resp.status_code == 200
    assert g_resp.json()["source"] == "heuristic"
    assert c_resp.status_code == 200
    assert c_resp.json()["source"] == "heuristic"
    assert d_resp.status_code == 200
    assert d_resp.json()["source"] == "heuristic"

    other_logs = [rec.getMessage() for rec in caplog.records if rec.name == "qontext"]
    assert len(other_logs) >= 3
    for msg in other_logs:
        assert "404" in msg
        assert "HTTPStatusError" in msg
        assert secret_gemini_key not in msg
        assert "x-goog-api-key" not in msg.lower()

    # Verify UI HTML and JS include the gemini/heuristic source badges
    html_resp = client.get("/")
    assert html_resp.status_code == 200
    assert 'id="brandSourceBadge"' in html_resp.text
    assert 'id="onboardSourceBadge"' in html_resp.text
    assert 'id="proposalSourceBadge"' in html_resp.text
    assert "data-source-badge=" in html_resp.text


def test_qontext_16_free_brand_drift_score_from_any_url_without_gemini_key_and_fix_it_onboarding(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify QONTEXT-16:
    - Without an account, paste a URL (through the SSRF-safe fetch) and get one big score
      for how far the site drifts from the stored brand, with the top 5 deviations and
      'Fix it' into onboarding.
    - Done when the Qontext preset produces a score and deviations without a Gemini key (pytest).
    """
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    # 1. Verify UI has the Free Brand Drift Score entry card, big score readout, top 5 deviations, and 'Fix it' button
    html_resp = client.get("/")
    assert html_resp.status_code == 200
    html_text = html_resp.text
    assert 'id="section-drift-score"' in html_text
    assert 'id="driftScoreForm"' in html_text
    assert 'id="driftUrlInput"' in html_text
    assert 'id="driftBigScoreValue"' in html_text
    assert 'id="driftDeviationsList"' in html_text
    assert 'id="driftFixItOnboardBtn"' in html_text
    assert "Fix it" in html_text

    js_resp = client.get("/static/app.js")
    assert js_resp.status_code == 200
    assert "/api/drift/score" in js_resp.text
    assert "triggerFixItIntoOnboarding" in js_resp.text

    # 2. On the stored Qontext preset (without GEMINI_API_KEY), score an external URL (https://stripe.com)
    drift_resp = client.post(
        "/api/drift/score",
        json={"url": "https://stripe.com", "fetch_live": False},
    )
    assert drift_resp.status_code == 200
    data = drift_resp.json()

    assert data["company_name"] == "Qontext"
    assert data["stored_brand"]["id"] == "qontext-ai"
    assert data["stored_brand"]["company_name"] == "Qontext"
    assert data["source"] == "heuristic"
    assert data["source_badge"] == "heuristic"
    assert isinstance(data["score"], int)
    assert isinstance(data["drift_score"], int)
    assert data["score"] == data["drift_score"]
    assert 1 <= data["drift_score"] <= 100
    assert data["alignment_score"] == 100 - data["drift_score"]
    assert data["deviation_count"] == 5
    assert len(data["deviations"]) == 5
    assert len(data["top_deviations"]) == 5

    for idx, dev in enumerate(data["deviations"], start=1):
        assert dev["rank"] == idx
        assert dev["category"]
        assert dev["title"]
        assert dev["observed"]
        assert dev["expected"]
        assert dev["message"]
        assert dev["fix"]

    # 3. Also verify scoring https://qontext.ai itself against the Qontext preset produces a valid score & 5 deviations
    qontext_self_resp = client.post(
        "/api/drift/score",
        json={"url": "qontext.ai", "fetch_live": False},
    )
    assert qontext_self_resp.status_code == 200
    qontext_self = qontext_self_resp.json()
    assert qontext_self["url"] == "https://qontext.ai"
    assert qontext_self["company_name"] == "Qontext"
    assert qontext_self["source"] == "heuristic"
    assert isinstance(qontext_self["drift_score"], int)
    assert 0 <= qontext_self["drift_score"] <= 100
    assert len(qontext_self["deviations"]) == 5
    # Drifted external domain (stripe.com) drifts further from Qontext than qontext.ai itself
    assert data["drift_score"] > qontext_self["drift_score"]

    # 4. Verify 'Fix it' onboarding payload works directly with POST /api/onboard/url
    fix_it = data["fix_it_onboarding"]
    assert fix_it["endpoint"] == "/api/onboard/url"
    fix_payload = dict(fix_it["payload"])
    fix_payload["fetch_live"] = False
    onboard_resp = client.post(fix_it["endpoint"], json=fix_payload)
    assert onboard_resp.status_code == 200
    onboard_data = onboard_resp.json()
    assert onboard_data["merge_counts"]["staged_proposed"] >= 1
    assert onboard_data["merge_counts"]["kept_accepted"] >= 1


def test_qontext_16_brand_drift_ssrf_safety_live_fetch_and_mocked_gemini(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify QONTEXT-16:
    - SSRF-safe fetch rejects loopback/private/link-local/non-http URLs and unsafe redirects with HTTP 422.
    - Works with live HTML signal extraction and mocked Gemini enrichment when GEMINI_API_KEY is set.
    """
    # 1. SSRF-blocked URLs return 422 before any network request
    for blocked_url in (
        "http://127.0.0.1:8000/admin",
        "http://localhost/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://192.168.1.1/",
        "http://10.0.0.1/",
        "file:///etc/passwd",
    ):
        r = client.post("/api/drift/score", json={"url": blocked_url, "fetch_live": True})
        assert r.status_code == 422, f"Expected 422 for SSRF target {blocked_url}, got {r.status_code}"

    # 2. Live HTML fetch with mocked public DNS and mocked Gemini
    monkeypatch.setenv("GEMINI_API_KEY", "test-drift-gemini-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")

    sample_html = """
    <html>
      <head>
        <title>Acme Cloud — Supercharge Your Workflow!</title>
        <meta name="description" content="We sort of built a revolutionary magic cloud platform!" />
        <style>
          body { background: #123456; color: #FF00AA; font-family: 'Comic Sans MS', cursive; }
        </style>
      </head>
      <body>
        <h1>UNLEASH REVOLUTIONARY CLOUD MAGIC!</h1>
      </body>
    </html>
    """

    class DummyLiveSiteResp:
        status_code = 200
        text = sample_html
        headers: dict[str, str] = {}

    monkeypatch.setattr(
        main_module.socket,
        "getaddrinfo",
        lambda host, port, proto=0: [
            (main_module.socket.AF_INET, main_module.socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))
        ],
    )
    monkeypatch.setattr(main_module.httpx.Client, "get", lambda self, url, **kw: DummyLiveSiteResp())

    mock_gemini_drift = {
        "drift_score": 84,
        "summary": "Acme Cloud drifts 84/100 from Qontext across neon palette, Comic Sans typography, and hype copy.",
        "deviations": [
            {
                "rank": i,
                "type": "measured" if i <= 3 else "judgement",
                "category": f"Deviation Category {i}",
                "title": f"Deviation Title {i}",
                "severity": "high",
                "observed": f"Observed signal {i}",
                "expected": f"Expected Qontext token {i}",
                "message": f"Detailed drift explanation {i}",
                "fix": f"Concrete onboarding fix {i}",
            }
            for i in range(1, 6)
        ],
    }

    class DummyGeminiDriftResp:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {
                "candidates": [
                    {"content": {"parts": [{"text": json.dumps(mock_gemini_drift)}]}}
                ]
            }

    original_post = main_module.httpx.Client.post

    def mock_gemini_post(self: Any, url: str, **kwargs: Any) -> Any:
        if "generativelanguage.googleapis.com" in str(url):
            assert kwargs["headers"]["x-goog-api-key"] == "test-drift-gemini-key"
            return DummyGeminiDriftResp()
        return original_post(self, url, **kwargs)

    monkeypatch.setattr(main_module.httpx.Client, "post", mock_gemini_post)

    resp = client.post("/api/drift", json={"url": "acme-cloud.example.com", "fetch_live": True})
    assert resp.status_code == 200
    g_data = resp.json()
    assert g_data["source"] == "gemini"
    assert g_data["drift_score"] == 84
    assert g_data["alignment_score"] == 16
    assert len(g_data["deviations"]) == 5
    assert g_data["signals"]["fetched"] is True
    assert "#123456" in g_data["signals"]["detected_hex_colors"]


def test_qontext_21_svg_allowlist_parser_blocks_slash_onload_set_animate_and_resanitizes_on_load(
    client: TestClient, isolated_state_file: Path
) -> None:
    """
    Regression test for QONTEXT-21 (Item 1):
    - <svg/onload=alert(1)> and <set attributeName="href" to="javascript:alert(2)"/> and <animate*>
      must be stripped by the defusedxml allowlist parser.
    - Stored logos on disk are re-sanitized on load and served clean across
      /brand.json, /export (/api/brand/export), /skill.md, and POST /mcp.
    """
    bypass_svg = (
        '<svg/onload=alert(1) viewBox="0 0 64 64">'
        '<a href="#safe-anchor">'
        '<set attributeName="href" to="javascript:alert(2)"/>'
        '<animate attributeName="xlink:href" values="javascript:alert(3)" />'
        '<animateTransform attributeName="transform" type="rotate" />'
        '<animateMotion path="M 0 0 L 10 10" />'
        '<rect x="8" y="8" width="48" height="48" fill="#0B0C0E" onbegin="alert(4)"/>'
        "</a>"
        '<foreignObject><div onload="alert(5)">bad</div></foreignObject>'
        '<script>alert(6)</script>'
        "</svg>"
    )

    post_resp = client.post(
        "/api/brand/logos",
        json={
            "name": "Bypass Probe Mark",
            "variant": "Security Probe",
            "svg": bypass_svg,
            "background": "#F7F5F0",
            "clearspace": "16px",
            "status": "accepted",
        },
    )
    assert post_resp.status_code == 200
    cleaned_svg = post_resp.json()["item"]["svg"]
    lower_cleaned = cleaned_svg.lower()

    assert "<rect" in lower_cleaned
    assert 'fill="#0b0c0e"' in lower_cleaned
    assert "onload" not in lower_cleaned
    assert "onbegin" not in lower_cleaned
    assert "<set" not in lower_cleaned
    assert "<animate" not in lower_cleaned
    assert "attributename" not in lower_cleaned
    assert "javascript:" not in lower_cleaned
    assert "foreignobject" not in lower_cleaned
    assert "<script" not in lower_cleaned

    # Simulate pre-existing poisoned SVG stored directly in brand_state.json on disk
    state_on_disk = json.loads(isolated_state_file.read_text(encoding="utf-8"))
    state_on_disk["logos"][0]["svg"] = (
        '<svg/onload=alert(1) viewBox="0 0 64 64">'
        '<set attributeName="href" to="javascript:alert(2)"/>'
        '<circle cx="32" cy="32" r="16" fill="#FF4F1F"/>'
        "</svg>"
    )
    isolated_state_file.write_text(json.dumps(state_on_disk), encoding="utf-8")

    # Verify re-sanitization on load across /brand.json, /export, /api/brand/export, /skill.md, and POST /mcp
    brand_json_resp = client.get("/brand.json")
    assert brand_json_resp.status_code == 200
    export_resp = client.get("/export")
    assert export_resp.status_code == 200
    api_export_resp = client.get("/api/brand/export")
    assert api_export_resp.status_code == 200
    skill_resp = client.get("/skill.md")
    assert skill_resp.status_code == 200
    mcp_resp = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 21,
            "method": "tools/call",
            "params": {"name": "get_brand_context", "arguments": {}},
        },
    )
    assert mcp_resp.status_code == 200

    for text_payload in (
        brand_json_resp.text,
        export_resp.text,
        api_export_resp.text,
        skill_resp.text,
        mcp_resp.text,
        isolated_state_file.read_text(encoding="utf-8"),
    ):
        low = text_payload.lower()
        assert "onload" not in low
        assert "<set" not in low
        assert "javascript:alert" not in low


def test_qontext_21_ssrf_cgnat_non_global_blocked_dns_pinned_and_100_64_state_reseeded(
    client: TestClient, isolated_state_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Regression test for QONTEXT-21 (Item 2):
    - CGNAT (100.64.0.0/10, e.g. http://100.64.0.1/) and any non-global IP (!ip.is_global)
      are rejected with HTTP 422 (both directly and after redirects).
    - Outbound fetch connects to the checked/pinned IP with zero second DNS resolution
      (preventing DNS rebinding).
    - Persisted state with a staged 100.64.0.1 proposal is automatically reseeded to clean Qontext demo state.
    """
    # 1. Direct CGNAT & non-global IP probes are rejected with 422 before any network call
    for non_global_url in (
        "http://100.64.0.1/",
        "https://100.64.0.1/",
        "http://100.127.255.254/",
        "http://192.0.2.1/",      # TEST-NET-1 (not is_global)
        "http://198.18.0.1/",     # Benchmarking 198.18.0.0/15 (not is_global)
        "http://198.51.100.1/",   # TEST-NET-2 (not is_global)
        "http://203.0.113.1/",    # TEST-NET-3 (not is_global)
        "http://[fc00::1]/",      # Unique local IPv6
        "http://[fe80::1]/",      # Link-local IPv6
    ):
        r_onboard = client.post("/api/onboard/url", json={"url": non_global_url, "fetch_live": False})
        assert r_onboard.status_code == 422, f"Expected 422 for {non_global_url}, got {r_onboard.status_code}"
        r_drift = client.post("/api/drift/score", json={"url": non_global_url, "fetch_live": False})
        assert r_drift.status_code == 422, f"Expected 422 for {non_global_url} on drift, got {r_drift.status_code}"

    # 2. Redirect to CGNAT 100.64.0.1 is rejected with 422
    monkeypatch.setattr(
        main_module.socket,
        "getaddrinfo",
        lambda host, port, proto=0: [
            (main_module.socket.AF_INET, main_module.socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))
        ],
    )

    class CgnatRedirectResp:
        status_code = 302
        headers = {"location": "http://100.64.0.1/internal"}
        text = ""

    monkeypatch.setattr(main_module.httpx.Client, "get", lambda self, url, **kw: CgnatRedirectResp())
    redir_resp = client.post("/api/onboard/url", json={"url": "https://public.example.com", "fetch_live": True})
    assert redir_resp.status_code == 422

    # 3. DNS rebinding protection: getaddrinfo is called ONLY ONCE and connect_tcp receives the pinned IP
    monkeypatch.undo()
    dns_lookup_calls: list[str] = []
    connected_hosts: list[tuple[str, int]] = []

    def rebinding_getaddrinfo(host: str, port: Any, proto: int = 0) -> list[Any]:
        dns_lookup_calls.append(host)
        if len(dns_lookup_calls) == 1:
            return [(main_module.socket.AF_INET, main_module.socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
        # If a second DNS resolution ever happened, it would rebind to 100.64.0.1 / 127.0.0.1
        return [(main_module.socket.AF_INET, main_module.socket.SOCK_STREAM, 6, "", ("100.64.0.1", 0))]

    monkeypatch.setattr(main_module.socket, "getaddrinfo", rebinding_getaddrinfo)

    def fake_base_connect_tcp(
        self: Any,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> Any:
        connected_hosts.append((host, port))
        raise OSError("Simulated network completion after verifying pinned IP")

    import httpcore

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", fake_base_connect_tcp)

    signals = main_module.fetch_website_signals("http://rebind-test.example.com", allow_network=True)
    assert signals["fetched"] is False
    # DNS was resolved strictly once, and the TCP socket connected directly to the pinned IP '93.184.216.34'
    assert dns_lookup_calls == ["rebind-test.example.com"]
    assert connected_hosts == [("93.184.216.34", 80)]

    # 4. Staged 100.64.0.1 proposal in state file is automatically removed and reseeded on load
    polluted_state = main_module._default_brand_state()
    polluted_state["staged_proposal_meta"] = {
        "company_name": "100",
        "url": "http://100.64.0.1/",
        "tagline": "Modern product experience and design system for 100.",
        "summary": "Synthesized from 100.64.0.1",
        "source": "heuristic",
    }
    isolated_state_file.write_text(json.dumps(polluted_state), encoding="utf-8")

    clean_resp = client.get("/api/brand")
    assert clean_resp.status_code == 200
    clean_brand = clean_resp.json()["brand"]
    assert clean_brand["id"] == "qontext-ai"
    assert clean_brand["company_name"] == "Qontext"
    assert clean_brand.get("staged_proposal_meta") is None
    assert "100.64.0.1" not in json.dumps(clean_brand)


def test_qontext_21_rate_limit_cf_connecting_ip_cross_worker_and_threadpool_gemini(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Regression test for QONTEXT-21 (Item 3):
    - Rate limiter keys on CF-Connecting-IP (taking precedence over X-Forwarded-For / proxy IP)
      and shares state across workers via SQLite so 11 /api/check calls in a minute return 429 on the 11th.
    - Gemini calls in POST /mcp and POST /api/voice run via run_in_threadpool so they don't block the event loop.
    """
    main_module.reset_rate_limits_and_cache()

    # 1. 10 calls to /api/check with the same CF-Connecting-IP (even with rotating proxy X-Forwarded-For) return 200;
    #    the 11th call returns 429.
    for i in range(10):
        r = client.post(
            "/api/check",
            json={"content": "Taste codified for every agent you run."},
            headers={
                "CF-Connecting-IP": "198.51.100.77",
                "X-Forwarded-For": f"172.70.0.{i + 1}",
            },
        )
        assert r.status_code == 200, f"Expected 200 on call {i + 1}, got {r.status_code}"

    # Clear in-memory dict to simulate a different uvicorn worker process reading shared SQLite state
    main_module._IP_REQUEST_LOG.clear()

    r_11 = client.post(
        "/api/check",
        json={"content": "Taste codified for every agent you run."},
        headers={
            "CF-Connecting-IP": "198.51.100.77",
            "X-Forwarded-For": "172.70.0.99",
        },
    )
    assert r_11.status_code == 429

    # A different CF-Connecting-IP has its own rate limit bucket
    r_other = client.post(
        "/api/check",
        json={"content": "Taste codified for every agent you run."},
        headers={
            "CF-Connecting-IP": "198.51.100.88",
            "X-Forwarded-For": "172.70.0.99",
        },
    )
    assert r_other.status_code == 200

    # 2. Verify /mcp and /api/voice delegate compliance/Gemini work through run_in_threadpool
    main_module.reset_rate_limits_and_cache()
    threadpool_funcs: list[str] = []
    orig_run_in_threadpool = main_module.run_in_threadpool

    async def tracking_run_in_threadpool(func: Any, *args: Any, **kwargs: Any) -> Any:
        threadpool_funcs.append(getattr(func, "__name__", str(func)))
        return await orig_run_in_threadpool(func, *args, **kwargs)

    monkeypatch.setattr(main_module, "run_in_threadpool", tracking_run_in_threadpool)

    mcp_res = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {
                "name": "check_output",
                "arguments": {"content": "Taste codified for every agent you run."},
            },
        },
    )
    assert mcp_res.status_code == 200
    assert "_handle_single_mcp_message" in threadpool_funcs

    threadpool_funcs.clear()
    voice_res = client.post(
        "/api/voice",
        files={"audio": ("draft.wav", b"RIFF1234WAVE", "audio/wav")},
        data={"transcript_fallback": "Taste codified for every agent you run."},
    )
    assert voice_res.status_code == 200
    assert "evaluate_brand_compliance" in threadpool_funcs


def test_static_js_syntax_check_with_node() -> None:
    """
    Run `node --experimental-default-type=module --check` (or `node --check`) on every .js file
    in app/static to guarantee valid JavaScript syntax before shipping.
    """
    import shutil
    import subprocess

    node_bin = shutil.which("node")
    if not node_bin and Path("/opt/node22/bin/node").is_file():
        node_bin = "/opt/node22/bin/node"
    if not node_bin:
        pytest.skip("node binary not available on system")

    static_dir = Path(main_module.STATIC_DIR)
    js_files = sorted(static_dir.rglob("*.js"))
    assert len(js_files) >= 1, "Expected at least one .js file in app/static"

    for js_file in js_files:
        proc = subprocess.run(
            [node_bin, "--experimental-default-type=module", "--check", str(js_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0 and "bad option" in (proc.stderr or "").lower():
            proc = subprocess.run(
                [node_bin, "--check", str(js_file)],
                capture_output=True,
                text=True,
                check=False,
            )
        assert proc.returncode == 0, f"JavaScript syntax check failed for {js_file.name}:\n{proc.stderr}"


def test_qontext_17_one_question_at_a_time_taste_check_flow_versions_and_live_preview(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify QONTEXT-17:
    - After the URL scan, present 5-6 one-question-at-a-time this-or-that questions
      with real colour swatches and live type samples.
    - Every question includes 'Both on purpose' and 'Not sure, leave it as a guess'.
    - Includes a live 'Your brand so far' preview that updates on every answer.
    - Each answer saves a new version in version history (`versions`), and the full flow
      completes in well under a minute (< 60s).
    - Also verifies version restore (`POST /api/brand/versions/{version_id}/restore`)
      and reset (`POST /api/onboard/taste-check/reset`).
    """
    import time

    # 1. Verify UI HTML and JS include the one-question-at-a-time Taste Check card, options, and 'Your brand so far' preview
    html_resp = client.get("/")
    assert html_resp.status_code == 200
    html_text = html_resp.text
    assert 'id="section-taste-check"' in html_text
    assert "Both on purpose" in html_text
    assert "Not sure, leave it as a guess" in html_text
    assert "Your brand so far" in html_text
    assert 'id="brandSoFarPreviewCard"' in html_text
    assert 'id="tasteVersionsList"' in html_text

    js_resp = client.get("/static/app.js")
    assert js_resp.status_code == 200
    assert "/api/onboard/taste-check/answer" in js_resp.text
    assert "renderBrandSoFarPreview" in js_resp.text
    assert "renderTasteCheckSession" in js_resp.text

    # 2. Run URL scan -> generates 5-6 taste-check questions with real swatches and type samples
    flow_start = time.monotonic()
    scan_resp = client.post(
        "/api/onboard/url",
        json={"url": "https://stripe.com", "fetch_live": False},
    )
    assert scan_resp.status_code == 200
    scan_data = scan_resp.json()
    assert "taste_check" in scan_data
    assert "brand_so_far" in scan_data
    assert scan_data["brand_so_far"]["title"] == "Your brand so far"

    session = scan_data["taste_check"]
    questions = session["questions"]
    assert 5 <= len(questions) <= 6
    assert session["current_index"] == 0
    assert session["answered_count"] == 0
    assert session["completed"] is False

    for q in questions:
        assert q["id"]
        assert q["prompt"]
        for opt_key in ("option_a", "option_b"):
            opt = q[opt_key]
            assert opt["label"]
            assert opt["swatch"]["primary_hex"].startswith("#")
            assert opt["type_sample"]["family"]
            assert opt["type_sample"]["text"]
        assert q["both_option"]["label"] == "Both on purpose"
        assert q["guess_option"]["label"] == "Not sure, leave it as a guess"

    # 3. GET /api/onboard/taste-check returns the active session and first question
    get_tc = client.get("/api/onboard/taste-check")
    assert get_tc.status_code == 200
    tc_payload = get_tc.json()
    assert tc_payload["current_question"]["id"] == questions[0]["id"]
    assert tc_payload["version_count"] == 0

    # 4. Answer all 6 questions one at a time using 'option_a', 'option_b', 'Both on purpose', and 'Not sure, leave it as a guess'
    choices_sequence = [
        "option_a",
        "both",                        # 'Both on purpose'
        "option_b",
        "Not sure, leave it as a guess",  # 'Not sure, leave it as a guess'
        "Both on purpose",
        "option_a",
    ]
    saved_version_ids: list[str] = []

    for idx, q in enumerate(questions):
        choice_val = choices_sequence[idx % len(choices_sequence)]
        ans_resp = client.post(
            "/api/onboard/taste-check/answer",
            json={"question_id": q["id"], "choice": choice_val},
        )
        assert ans_resp.status_code == 200
        ans_data = ans_resp.json()

        # Each answer creates a new version (1, 2, 3, 4, 5, 6)
        expected_v_num = idx + 1
        assert ans_data["version_count"] == expected_v_num
        assert len(ans_data["versions"]) == expected_v_num
        ver = ans_data["version"]
        assert ver["version_number"] == expected_v_num
        assert ver["question_id"] == q["id"]
        saved_version_ids.append(ver["id"])

        # Live 'Your brand so far' preview updates with every answer
        so_far = ans_data["brand_so_far"]
        assert so_far["title"] == "Your brand so far"
        assert so_far["answered_count"] == expected_v_num
        assert so_far["version_count"] == expected_v_num
        assert so_far["latest_version_number"] == expected_v_num
        assert len(so_far["swatches"]) >= 3
        assert len(so_far["type_samples"]) >= 2

        # One-question-at-a-time progression advances current_index
        tc_after = ans_data["taste_check"]
        if idx < len(questions) - 1:
            assert tc_after["completed"] is False
            assert tc_after["current_index"] == idx + 1
            assert ans_data["current_question"]["id"] == questions[idx + 1]["id"]
        else:
            assert tc_after["completed"] is True
            assert tc_after["answered_count"] == len(questions)

    total_elapsed_s = time.monotonic() - flow_start
    assert total_elapsed_s < 60.0, f"Expected taste check flow to complete in < 60s, took {total_elapsed_s:.2f}s"

    # 5. Verify version list endpoint and restoring an earlier version (v2)
    versions_resp = client.get("/api/brand/versions")
    assert versions_resp.status_code == 200
    assert versions_resp.json()["version_count"] == len(questions)

    restore_resp = client.post(f"/api/brand/versions/{saved_version_ids[1]}/restore")
    assert restore_resp.status_code == 200
    assert restore_resp.json()["restored_version"]["version_number"] == 2
    assert restore_resp.json()["brand"]["current_version"] == 2

    # 6. Verify resetting the taste-check session and validation errors (404 / 422)
    reset_tc = client.post("/api/onboard/taste-check/reset")
    assert reset_tc.status_code == 200
    assert reset_tc.json()["taste_check"]["answered_count"] == 0
    assert reset_tc.json()["taste_check"]["completed"] is False

    bad_choice = client.post(
        "/api/onboard/taste-check/answer",
        json={"question_id": questions[0]["id"], "choice": "invalid_choice_xyz"},
    )
    assert bad_choice.status_code == 422

    missing_q = client.post(
        "/api/onboard/taste-check/answer",
        json={"question_id": "nonexistent-question-id", "choice": "option_a"},
    )
    assert missing_q.status_code == 404
    missing_ver = client.post("/api/brand/versions/v999-nonexistent/restore")
    assert missing_ver.status_code == 404


def test_qontext_22_strict_hex_validation_and_forbid_extra_fields(client: TestClient) -> None:
    """
    Verify QONTEXT-22:
    - POST /api/brand/colors {"hex": "not-a-hex"} returns 422 instead of 200 with #0B0C0E.
    - POST /api/brand/rules with unknown fields (or fields from other sections, or empty body) returns 422
      instead of creating a placeholder rule.
    - Extra/unknown fields are rejected with 422 across POST and PATCH /api/brand/{section}.
    """
    initial_brand = client.get("/api/brand").json()["brand"]
    initial_colors_count = len(initial_brand["colors"])
    initial_rules_count = len(initial_brand["rules"])

    # 1. Invalid hex codes on POST and PATCH /api/brand/colors and /api/brand/logos must return 422
    for bad_hex in ("not-a-hex", "#12345", "#1234567", "#GGGGGG", "rgb(0,0,0)", ""):
        res_post_col = client.post("/api/brand/colors", json={"name": "Bad Hex", "hex": bad_hex})
        assert res_post_col.status_code == 422, f"Expected 422 for POST colors hex={bad_hex!r}, got {res_post_col.status_code}"

        res_only_hex = client.post("/api/brand/colors", json={"hex": bad_hex})
        assert res_only_hex.status_code == 422, f"Expected 422 for POST colors {{'hex': {bad_hex!r}}}"

        res_patch_col = client.patch("/api/brand/colors/col-1", json={"hex": bad_hex})
        assert res_patch_col.status_code == 422, f"Expected 422 for PATCH colors hex={bad_hex!r}"

        res_post_logo = client.post("/api/brand/logos", json={"name": "Bad Bg", "background": bad_hex})
        assert res_post_logo.status_code == 422, f"Expected 422 for POST logos background={bad_hex!r}"

        res_patch_logo = client.patch("/api/brand/logos/log-1", json={"background": bad_hex})
        assert res_patch_logo.status_code == 422, f"Expected 422 for PATCH logos background={bad_hex!r}"

    # Verify no placeholder colour was added
    assert len(client.get("/api/brand").json()["brand"]["colors"]) == initial_colors_count

    # 2. Unknown or extra fields on POST /api/brand/rules (and other sections) must return 422
    for invalid_rule_payload in (
        {"unknown_field": "unexpected"},
        {"rule": "Use sentence case", "extra": 123},
        {"name": "Wrong section field", "hex": "#112233"},
        {"do": "Valid do", "unexpected_extra": "forbid me"},
        {},
    ):
        res_rule = client.post("/api/brand/rules", json=invalid_rule_payload)
        assert res_rule.status_code == 422, (
            f"Expected 422 for POST /api/brand/rules {invalid_rule_payload}, got {res_rule.status_code}: {res_rule.text}"
        )

    # Verify no placeholder rule was created
    assert len(client.get("/api/brand").json()["brand"]["rules"]) == initial_rules_count

    # 3. Cross-section or unknown fields on PATCH /api/brand/{section}/{id} and other endpoints return 422
    assert client.patch("/api/brand/rules/rul-1", json={"unknown_key": "value"}).status_code == 422
    assert client.patch("/api/brand/rules/rul-1", json={"hex": "#112233"}).status_code == 422
    assert client.patch("/api/brand/colors/col-1", json={"do": "Wrong section field"}).status_code == 422
    assert client.post("/api/brand/colors", json={"unknown": "field"}).status_code == 422
    assert client.post("/api/brand/colors", json={}).status_code == 422
    assert client.put("/api/brand/meta", json={"company_name": "Qontext", "extra_field": "nope"}).status_code == 422


def test_qontext_22_launch_post_demo_fast_10s_gemini_cap_and_measured_34_to_100(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """
    Verify QONTEXT-22:
    - Gemini timeout is capped at 10.0s (GEMINI_TIMEOUT_SECONDS == 10.0).
    - POST /api/demo/launch-post makes at most 1 Gemini network call (for drafting posts)
      and runs compliance checks through the instant heuristic path (0 extra Gemini calls),
      returning the measured 34 -> 100 before/after score transition.
    - All state writes remain strictly inside tmp_path (never touching live app/state/).
    """
    assert main_module.GEMINI_TIMEOUT_SECONDS == 10.0
    assert main_module.STATE_DIR == tmp_path
    assert main_module.STATE_FILE == tmp_path / "brand_state.json"

    # 1. Heuristic path is instant and shows the measured 34 -> 100 score transition
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    resp_heur = client.post("/api/demo/launch-post", json={"format": "copy"})
    assert resp_heur.status_code == 200
    heur_data = resp_heur.json()
    assert heur_data["source"] == "heuristic"
    assert heur_data["elapsed_ms"] < 500
    assert heur_data["off_brand"]["score"] == 34
    assert heur_data["on_brand"]["score"] == 100
    assert heur_data["comparison"]["score_before"] == 34
    assert heur_data["comparison"]["score_after"] == 100
    assert heur_data["comparison"]["score_transition"] == "34 → 100"

    # 2. With GEMINI_API_KEY set, POST /api/demo/launch-post caps timeout at 10s and calls Gemini ONLY ONCE
    monkeypatch.setenv("GEMINI_API_KEY", "test-fast-demo-key")
    gemini_call_count = 0
    observed_timeouts: list[Any] = []

    orig_client_init = main_module.httpx.Client.__init__

    def tracking_client_init(self: Any, *args: Any, **kwargs: Any) -> None:
        if "timeout" in kwargs:
            observed_timeouts.append(kwargs["timeout"])
        orig_client_init(self, *args, **kwargs)

    class DummyFastDemoGeminiResp:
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
                                            "on_brand_post": (
                                                "Qontext 2.0 is live with verified MCP brand tokens.\n\n"
                                                "Codify typographic hierarchy and token rules so every agent ships on-brand on the first pass."
                                            ),
                                            "off_brand_post": (
                                                "WAITLIST ACCESS FOR QONTEXT!\n\n"
                                                "We sort of built a revolutionary, intuitive update to help teams ship faster."
                                            ),
                                        }
                                    )
                                }
                            ]
                        }
                    }
                ]
            }

    orig_post = main_module.httpx.Client.post

    def counting_gemini_post(self: Any, url: str, **kwargs: Any) -> Any:
        nonlocal gemini_call_count
        if "generativelanguage.googleapis.com" in str(url):
            gemini_call_count += 1
            return DummyFastDemoGeminiResp()
        return orig_post(self, url, **kwargs)

    monkeypatch.setattr(main_module.httpx.Client, "__init__", tracking_client_init)
    monkeypatch.setattr(main_module.httpx.Client, "post", counting_gemini_post)

    resp_gem = client.post("/api/demo/launch-post", json={"format": "copy"})
    assert resp_gem.status_code == 200
    gem_data = resp_gem.json()
    assert gem_data["source"] == "gemini"
    assert gemini_call_count == 1, f"Expected exactly 1 Gemini call in launch-post demo, got {gemini_call_count}"
    assert all(t <= 10.0 for t in observed_timeouts if isinstance(t, (int, float)))
    assert gem_data["comparison"]["score_before"] == 34
    assert gem_data["comparison"]["score_after"] == 100
    assert gem_data["comparison"]["score_transition"] == "34 → 100"


def test_qontext_13_export_counts_modal_close_reject_labels_undo_and_mobile_header(
    client: TestClient,
) -> None:
    """
    Verify QONTEXT-13:
    1. Export counts: /api/brand/export and /brand.json compute accurate non-zero section counts
       (logos, colours, typography, voice, examples, rules) even when a preset (like Linear or Stripe)
       has items in 'proposed' state, and computeExportCounts in app.js renders real counts instead of
       '12 total brand items (0 logos, 0 colours...)'.
    2. Code panel pre-wrap: #exportCodeOutput has pre-wrap and overflow-y scroll without clipping.
    3. Modal close & Escape: Escape key closes open modals (#itemModal and #exportModal), and modal close
       buttons have aria-label="Close modal" with visible '✕ Close' label.
    4. Reject button & 5s Undo toast: every card's reject button has aria-label="Reject item", and
       rejecting an item shows a 5000ms Undo toast that restores the rejected item via
       POST /api/brand/{section}/{item_id}/restore.
    5. At 390px mobile width (@media (max-width: 40rem)), header controls (.booth-header-inner, .booth-toolbar)
       stack vertically so nothing clips.
    """
    # 1. Verify export counts on Qontext (Default), Linear (12 proposed items), and Stripe (12 proposed items)
    qontext_export = client.get("/api/brand/export").json()
    q_counts = qontext_export["counts"]
    assert q_counts["total_items"] == 21
    assert q_counts["logos"] == 2
    assert q_counts["colors"] == 3
    assert q_counts["typography"] == 2
    assert q_counts["voice"] == 2
    assert q_counts["examples"] == 2
    assert q_counts["rules"] == 2

    # Load Linear preset (12 items, all initially proposed) -> export counts must NOT be 0
    client.post("/api/presets/linear-app/load")
    linear_export = client.get("/api/brand/export").json()
    l_counts = linear_export["counts"]
    assert l_counts["total_items"] == 12
    assert l_counts["logos"] == 1
    assert l_counts["colors"] == 4
    assert l_counts["typography"] == 2
    assert l_counts["voice"] == 2
    assert l_counts["examples"] == 1
    assert l_counts["rules"] == 2
    assert l_counts["accepted_logos"] == 1
    assert l_counts["accepted_colors"] == 4
    assert l_counts["accepted_typography"] == 2
    assert l_counts["accepted_voice"] == 2
    assert l_counts["accepted_examples"] == 1
    assert l_counts["accepted_rules"] == 2

    # Load Stripe preset (12 items, all initially proposed) -> export counts must NOT be 0
    client.post("/api/presets/stripe-com/load")
    stripe_export = client.get("/api/brand/export").json()
    s_counts = stripe_export["counts"]
    assert s_counts["total_items"] == 12
    assert s_counts["logos"] == 1
    assert s_counts["colors"] == 4
    assert s_counts["typography"] == 2
    assert s_counts["voice"] == 2
    assert s_counts["examples"] == 1
    assert s_counts["rules"] == 2
    assert s_counts["accepted_logos"] == 1
    assert s_counts["accepted_colors"] == 4

    # Reset back to Qontext preset
    client.post("/api/brand/reset")

    # 2. Test rejecting an item (DELETE or POST /reject) and undoing the reject via POST /restore
    before_colors = client.get("/api/brand").json()["brand"]["colors"]
    target_color = before_colors[1]  # col-2 Warm Alabaster at index 1
    target_id = target_color["id"]
    assert len(before_colors) == 5

    del_resp = client.delete(f"/api/brand/colors/{target_id}")
    assert del_resp.status_code == 200
    after_del_colors = del_resp.json()["brand"]["colors"]
    assert len(after_del_colors) == 4
    assert all(c["id"] != target_id for c in after_del_colors)

    # Undo reject -> restores item at its original position with all fields intact
    restore_resp = client.post(f"/api/brand/colors/{target_id}/restore")
    assert restore_resp.status_code == 200
    restored_data = restore_resp.json()
    assert restored_data["restored"] == target_id
    assert restored_data["item"]["name"] == target_color["name"]
    assert restored_data["item"]["hex"] == target_color["hex"]
    restored_colors = restored_data["brand"]["colors"]
    assert len(restored_colors) == 5
    assert restored_colors[1]["id"] == target_id

    # Also test POST /api/brand/{section}/{item_id}/reject alias + restore
    reject_resp = client.post("/api/brand/logos/log-3/reject")
    assert reject_resp.status_code == 200
    assert all(l["id"] != "log-3" for l in reject_resp.json()["brand"]["logos"])
    undo_logo_resp = client.post("/api/brand/logos/log-3/restore")
    assert undo_logo_resp.status_code == 200
    assert any(l["id"] == "log-3" for l in undo_logo_resp.json()["brand"]["logos"])

    # Invalid section or unknown rejected item returns 400 / 404
    assert client.post("/api/brand/invalid_sec/x/restore").status_code == 400
    assert client.post("/api/brand/colors/nonexistent-id-999/restore").status_code == 404

    # 3. Verify HTML, JS, and CSS for modal close, Escape handler, aria-label="Reject item", 5s Undo toast, pre-wrap code, and 390px header stacking
    html_text = client.get("/").text
    js_text = client.get("/static/app.js").text
    css_text = client.get("/static/styles.css").text

    assert 'aria-label="Close modal"' in html_text
    assert 'id="toastUndoBtn"' in html_text
    assert "whitespace-pre-wrap" in html_text
    assert 'aria-label="Reject item"' in js_text
    assert "computeExportCounts" in js_text
    assert "durationMs: 5000" in js_text
    assert 'e.key === "Escape"' in js_text
    assert "/restore" in js_text
    assert "#exportCodeOutput" in css_text
    assert "white-space: pre-wrap" in css_text
    assert "@media (max-width: 40rem)" in css_text
    assert ".booth-toolbar" in css_text


def test_qontext_18_separate_measured_rules_and_judgement_calls_confidence_person_routing_and_slider(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify QONTEXT-18:
    - In /api/check output and the UI, separate measured findings (colour, font, size, banned words: auto-fixable)
      from judgement calls (tone, hierarchy) with a confidence, and send anything below 0.6 confidence to a person.
    - Show a before/after slider for the auto-fix.
    - Done when a check returns both groups and the UI shows them apart.
    """
    # 1. Verify UI HTML, JS, and CSS for separated Measured Findings vs. Judgement Calls groups,
    #    Sent to a Person (< 0.60 confidence) escalation tray, and the Before/After Auto-Fix slider.
    html_resp = client.get("/")
    assert html_resp.status_code == 200
    html_text = html_resp.text
    assert 'id="measuredRulesGroupCard"' in html_text
    assert 'data-check-group="measured"' in html_text
    assert 'id="judgementCallsGroupCard"' in html_text
    assert 'data-check-group="judgement"' in html_text
    assert 'id="sentToPersonQueueBox"' in html_text
    assert 'id="sentToPersonList"' in html_text
    assert 'id="checkAutoFixSliderPanel"' in html_text
    assert 'id="autoFixBeforeAfterSlider"' in html_text
    assert 'type="range"' in html_text
    assert 'id="autoFixSplitViewport"' in html_text
    assert 'id="autoFixBeforePane"' in html_text
    assert 'id="autoFixAfterOverlay"' in html_text

    js_resp = client.get("/static/app.js")
    assert js_resp.status_code == 200
    js_text = js_resp.text
    assert "updateAutoFixBeforeAfterSlider" in js_text
    assert "Auto-Fixable" in js_text
    assert "Sent to a Person" in js_text
    assert "data-confidence=" in js_text

    # 2. Check HTML payload containing all 4 measured dimensions (colour, font, size, banned_words)
    #    plus judgement calls (tone and hierarchy, including < 0.6 confidence sent to a person).
    sample_html = (
        '<section style="background: #123456; color: #FF00FF; font-family: Comic Sans MS, cursive; font-size: 9px;">\n'
        "  <h1>UNLEASH REVOLUTIONARY BRAND MAGIC!</h1>\n"
        "  <h3>Skipped H2 Subhead</h3>\n"
        "  <p>Are you tired of drift? We sort of think our intuitive platform will maybe help your team build better.</p>\n"
        "</section>"
    )
    resp = client.post("/api/check", json={"content": sample_html, "format": "html"})
    assert resp.status_code == 200
    data = resp.json()

    assert data["confidence_threshold"] == 0.6
    assert "groups" in data
    assert "measured_findings" in data["groups"]
    assert "judgement_calls" in data["groups"]
    assert "sent_to_person" in data["groups"]

    measured = data["measured_findings"]
    judgement = data["judgement_calls"]
    sent_to_person = data["sent_to_person"]

    assert len(measured) >= 4
    assert len(judgement) >= 2
    assert measured == data["measured_violations"]
    assert judgement == data["judgement_violations"]

    # Every measured finding is auto_fixable=True and covers colour, font, size, and banned_words
    measured_dimensions = {m["dimension"] for m in measured}
    assert {"colour", "font", "size", "banned_words"}.issubset(measured_dimensions)
    for m in measured:
        assert m["type"] == "measured"
        assert m["group"] == "measured"
        assert m["auto_fixable"] is True
        assert m["routed_to_person"] is False

    # Judgement calls cover tone and hierarchy, carry a confidence (0..1), and anything < 0.6 is sent to a person
    judgement_dimensions = {j["dimension"] for j in judgement}
    assert {"tone", "hierarchy"}.issubset(judgement_dimensions)
    low_conf_items = [j for j in judgement if j["confidence"] < 0.6]
    high_conf_items = [j for j in judgement if j["confidence"] >= 0.6]
    assert len(low_conf_items) >= 1
    assert len(high_conf_items) >= 1

    for j in judgement:
        assert j["type"] == "judgement"
        assert j["group"] == "judgement"
        assert j["auto_fixable"] is False
        assert 0.0 <= j["confidence"] <= 1.0
        if j["confidence"] < 0.6:
            assert j["routed_to_person"] is True
            assert j["sent_to_person"] is True
            assert j["needs_human_review"] is True
            assert j["routing"] == "person"
            assert j["assigned_to"] == "Human Brand Reviewer"
            assert j in sent_to_person
        else:
            assert j["routed_to_person"] is False
            assert j["sent_to_person"] is False

    assert data["counts"]["auto_fixable"] == len(measured)
    assert data["counts"]["sent_to_person"] == len(sent_to_person)
    assert len(sent_to_person) == len(low_conf_items)

    # Verify auto_fix before/after payload for the slider resolves colour, font, size, and banned words
    auto_fix = data["auto_fix"]
    assert auto_fix["before"] == sample_html
    assert auto_fix["after"] == data["fixed_content"]
    assert auto_fix["auto_fixable_count"] == len(measured)
    assert len(auto_fix["changes"]) == len(measured)
    assert "#123456" not in auto_fix["after"]
    assert "Comic Sans MS" not in auto_fix["after"]
    assert "font-size: 9px" not in auto_fix["after"]
    assert "font-size: 0.8125rem" in auto_fix["after"]
    assert "revolutionary" not in auto_fix["after"].lower()

    # 3. Also test Gemini-backed /api/check returning both >= 0.6 and < 0.6 confidence judgement calls
    monkeypatch.setenv("GEMINI_API_KEY", "test-qontext-18-gemini-key")

    mock_gemini_payload = {
        "judgement_violations": [
            {
                "category": "Tone of Voice Cadence",
                "dimension": "tone",
                "rule": "Architectural Clarity",
                "severity": "warning",
                "excerpt": "We sort of built a tool",
                "message": "Hedging language dilutes technical authority.",
                "fix": "State the capability directly.",
                "replacement": "We built a deterministic system",
                "confidence": 0.88,
                "needs_human_review": False,
            },
            {
                "category": "Ambiguous Visual Hierarchy",
                "dimension": "hierarchy",
                "rule": "Focal CTA vs Headline Weight",
                "severity": "info",
                "excerpt": "<h1>...</h1><h3>...</h3>",
                "message": "Unclear whether secondary subhead should be H2 or eyebrow kbd.",
                "fix": "Send to human designer for hierarchy review.",
                "replacement": "",
                "confidence": 0.45,
                "needs_human_review": False,
            },
        ],
        "fixed_content": "<section style=\"color: #0B0C0E;\">We built a deterministic system.</section>",
        "summary": "Measured rules auto-fixed; 1 low-confidence hierarchy call (0.45) sent to a person.",
    }

    class DummyGeminiCheck18Resp:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {
                "candidates": [
                    {"content": {"parts": [{"text": json.dumps(mock_gemini_payload)}]}}
                ]
            }

    orig_post = main_module.httpx.Client.post

    def mock_gemini_post(self: Any, url: str, **kwargs: Any) -> Any:
        if "generativelanguage.googleapis.com" in str(url):
            return DummyGeminiCheck18Resp()
        return orig_post(self, url, **kwargs)

    monkeypatch.setattr(main_module.httpx.Client, "post", mock_gemini_post)

    gem_resp = client.post(
        "/api/check",
        json={"content": '<div style="color: #FF00AA; font-size: 8px;">We sort of built a tool!</div>'},
    )
    assert gem_resp.status_code == 200
    gem_data = gem_resp.json()
    assert gem_data["source"] == "gemini"
    assert len(gem_data["measured_findings"]) >= 3  # colour #FF00AA, size 8px, exclamation '!'
    assert len(gem_data["judgement_calls"]) == 2
    assert len(gem_data["sent_to_person"]) == 1
    escalated = gem_data["sent_to_person"][0]
    assert escalated["confidence"] == 0.45
    assert escalated["routed_to_person"] is True
    assert escalated["sent_to_person"] is True
    assert escalated["assigned_to"] == "Human Brand Reviewer"