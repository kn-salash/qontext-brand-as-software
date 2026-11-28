# Qontext: Brand as Software

Built from scratch at the hackathon by Gemini agents working the Queueboard queue, reviewed and tested by the team.

## What Qontext Does

Qontext turns a company's brand into a living software system that humans shape and AI agents put to work:
1. **Brand Home (`/` & `/api/brand`)**: A living workspace storing **Logos & Marks**, **Colour System**, **Typography Hierarchy**, **Tone of Voice Pillars**, **Exemplary Work & Snippets**, and **Do / Don't Guardrails**—each equipped with explicit, editable **Guidance for Agents** (`agent_guidance`).
2. **Agent-Driven URL Onboarding (`/api/onboard/url` & `/api/onboard/followup`)**: Point Qontext at any company website URL to extract HTML signals and synthesize candidate brand items via Gemini (`GEMINI_MODEL`, default `gemini-3.8-flash`) with a deterministic heuristic fallback when no API key is configured. Onboarding merges new items as `proposed` for review while preserving all `accepted` brand items, and surfaces 2–3 targeted follow-up questions when a site's HTML signals are weak.
3. **Brand in Action: Agent Exports & Live Compliance Checker (`GET /brand.json`, `GET /skill.md`, `POST /check`, `/api/brand/guidance/enhance`, `/api/brand/export`)**: Expose structured design tokens and agent guidance at `/brand.json`, an executable agent skill file at `/skill.md`, and a compliance verifier at `POST /check` that evaluates copy or HTML and returns deterministic **Measured Rule** violations vs. nuanced **Judgement Calls** with concrete fixes and corrected output (`fixed_content`).
4. **Gradium Brand Voice (`POST /api/voice`, `POST /api/voice/tts`, `GET /api/voice/catalog`)**: Store an editable per-brand Gradium `voice_id` (`2rvLkgYrTjtRKncj` for Qontext, `So1JQqkLvBzUhTIP` for Linear, `KWJiFWu2O9nMPYcR` for Stripe). Click **"Hear it"** on any tone-of-voice pillar, exemplar snippet, brand tagline, or corrected copy to speak it via Gradium TTS, or use **"Check a spoken draft"** (push-to-talk `MediaRecorder` up to 30 s / 2 MB) to transcribe a spoken pitch via Gradium STT, run `/api/check`, and hear the spoken compliance review.

## How to Run

```bash
pip install -r requirements.txt
# Optional: enable live Gemini synthesis & Gradium Brand Voice
export GEMINI_API_KEY="your-api-key"
export GEMINI_MODEL="gemini-3.8-flash"
export GRADIUM_API_KEY="your-gradium-api-key"

uvicorn app.main:app --reload --port 8000
```

Open `http://localhost:8000` to use the Brand Home single-page workspace.

## Running Tests

```bash
python -m pytest -q -x
```

## Completed Features

- **QONTEXT-1**: FastAPI backend + responsive single-page Brand Home frontend (`app/static/index.html`, `app/static/app.js`, `app/static/styles.css`). JSON-persisted brand state (`app/state/brand_state.json`) seeded from `app/data/seed_brands.json` covering logos, colours, typography, tone of voice, examples, and guardrails—each with editable agent guidance, preset switching, URL onboarding, live specimen preview, MCP/Markdown/CSS export, `GET /healthz`, and full pytest coverage in `tests/test_app.py`.
- **QONTEXT-2**: Agent onboarding from a website URL (`POST /api/onboard/url`, `POST /api/brand/{section}/{item_id}/accept`, `PATCH /api/brand/{section}/{item_id}`, and `POST /api/brand/accept-all`). Paste any company URL so Gemini (`GEMINI_MODEL`, default `gemini-3.8-flash`, with heuristic fallback) proposes colours, typography, tone of voice, and do/don't rules; users review proposed counts in the proposal review strip, filter proposed items, and accept or edit each item individually.
- **QONTEXT-3**: Brand in action API & live compliance checker (`GET /brand.json`, `GET /skill.md`, and `POST /check`). Agents fetch machine-readable tokens from `/brand.json` and frontmatter-equipped skill instructions from `/skill.md`. `POST /check` inspects copy or HTML against the active brand system, separating deterministic **measured rule** violations (off-palette hex codes, unapproved font families, ALL-CAPS headings, exclamation marks, banned buzzwords, CSS gradients) from nuanced **judgement calls** (tone of voice drift, hedging qualifiers, sentence cadence, rhetorical questions, visual coherence) with concrete fixes, human-review flags, and an auto-corrected `fixed_content` output, plus an interactive Section 07 Checker UI in Brand Home.
- **QONTEXT-5**: Non-destructive onboarding proposal staging (`merge_onboarding_proposal` in `app/main.py`) that merges extracted items as `proposed` for review without overwriting existing `accepted` brand items or curated brand metadata. Added HTML signal strength evaluation (`evaluate_signal_strength`) that asks 2–3 follow-up questions when site signals are weak, `POST /api/onboard/followup` + UI panel to refine proposals from user answers, and expanded `tests/test_app.py` covering every endpoint with mocked Gemini.
- **QONTEXT-8**: SSRF hardening on `/api/onboard/url` and `normalize_url` (`_validate_public_hostname`, `_validate_ip_address`, and manual redirect inspection in `fetch_website_signals`). Enforces `http(s)` only, resolves hostnames via DNS, rejects `localhost`, loopback (`127.0.0.1`, `::1`), private (`10.x`, `172.16.x`, `192.168.x`), link-local (`169.254.169.254`), and reserved IPs with HTTP `422` before any network request is sent, re-validates every redirect hop, and displays inline validation errors in the onboarding UI (`#onboardErrorBanner`).
- **QONTEXT-9**: Stored XSS remediation for logo SVGs. Added `sanitize_svg` in `app/main.py` applied on logo creation (`POST /api/brand/logos`), updates (`PATCH /api/brand/logos/{id}`), onboarding proposal normalization, and state load to strip `<script>`, `<foreignObject>`, all `on*` event handler attributes, and `javascript:`/`data:`/external `href`/`xlink:href` attributes while preserving valid vector geometry and local `#fragment` references. Updated `renderLogos()` and `renderLiveSpecimen()` in `app/static/app.js` to render logos via `<img src='data:image/svg+xml;utf8,...'>` instead of injecting raw SVG markup into `innerHTML`.
- **QONTEXT-10**: Atomic state persistence and stricter field validation. Added a process-wide reentrant lock (`STATE_LOCK`) around all `load -> modify -> save` cycles, atomic writes via `tempfile.mkstemp` + `os.fsync` + `os.replace`, and error logging + HTTP `500` on corrupted state JSON instead of silently reseeding. Added Pydantic validation returning HTTP `422` for out-of-range `confidence` (`0..1`), blank `name` or `company_name`, text fields over 2,000 characters, and SVG payloads over 50KB, backed by a 16-writer + 8-reader threaded `TestClient` concurrency test suite.
- **QONTEXT-14**: Input size caps, Gemini endpoint rate limiting, daily quota fallback, and onboarding URL caching. Enforced explicit `max_length` constraints (`url` 2,048 chars, `notes` 2,000 chars, `context` 1,000 chars), a per-IP sliding-window limit of 10 requests/minute on `/api/onboard/url`, `/api/onboard/followup`, and `/api/brand/guidance/enhance` (returning HTTP `429` on the 11th call without invoking Gemini), a daily Gemini call cap (`DAILY_GEMINI_CAP`) that gracefully falls back to deterministic heuristics, and canonical normalized-URL caching (`_ONBOARD_URL_CACHE`) to prevent duplicate Gemini onboarding calls.
- **QONTEXT-19**: Gradium brand voice (`gradium==0.6.5` + REST STT/TTS). Added editable per-brand `voice_id` stored in brand JSON and seed presets (`app/data/seed_brands.json`), `GET /api/voice/catalog`, `POST /api/voice/tts` (**"Hear it"** on any tone-of-voice pillar, exemplar snippet, tagline, or fixed copy), and `POST /api/voice` (**"Check a spoken draft"** via browser `MediaRecorder` push-to-talk up to 30 s / 2 MB -> Gradium STT -> `/api/check` compliance engine -> spoken reply via Gradium TTS). Enforced a 2 MB audio size cap (`413`), 10 voice turns/min per-IP rate limiting (`429`), and graceful text-only fallback with a visible UI notice when `GRADIUM_API_KEY` is missing or Gradium is unavailable.