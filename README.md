# Qontext: Brand as Software

> Submission for the **"Brand as Software"** track by **Qontext**.
> Built at **Big Berlin Hack, 28-29 Nov 2026**, team **Maestro**.

**Live demo:** https://necessarily-stated-carefully-mixed.trycloudflare.com (temporary Cloudflare tunnel)

Demo video: https://kn-salash.github.io/qontext-brand-as-software/ (under 2 min, plays in the browser; narrated with Gradium TTS). File: [docs/qontext-demo.mp4](docs/qontext-demo.mp4)

## Pitch

Brand guidelines live in PDFs that no agent reads, so every AI-generated post, page and pitch drifts off-brand. Qontext turns a brand into software: point it at a company URL and Gemini drafts the brand system (colours, typography, tone of voice, examples, do/don't rules), a one-question-at-a-time taste check lets a human confirm it in under a minute, and every item carries explicit guidance for agents. The result is served to coding and copywriting agents over MCP, `brand.json` and a downloadable `skill.md`, and enforced by a compliance checker that separates measured rule violations (auto-fixable) from judgement calls (routed to a person when confidence is low). Gradium gives the brand a voice: hear on-brand copy spoken, or speak a draft and get a spoken compliance review.

## How it was built

The app was built from scratch during the hackathon by **Gemini CLI agents** (commits authored as `Gemini CLI (gemini-4-argon)`) picking work cards (`QONTEXT-1` ... `QONTEXT-22`) from a **Queueboard** queue, following the build rules in [`GEMINI.md`](GEMINI.md). **Claude** designed the brief and the work cards, and reviewed and tested each delivery (several cards, e.g. QONTEXT-8/9/21, are security fixes raised in review). The full git history is kept as proof: it starts on 2026-11-28 with the brief and README.

## Who it helps and why it matters

Companies now publish more content through AI agents than through people, and every agent ignores the brand PDF. Qontext makes the brand something agents can read and check against.

- **Marketing and brand teams:** stop rewriting off-brand AI drafts by hand. Every draft is scored against the brand and comes back with the fixes (the demo goes from 34 to 100).
- **Founders and small teams without a brand team:** get a working brand system from their website in under a minute, then refine it with a short taste check, with no agency.
- **Developers and AI agent builders:** plug the brand into Claude Code, Cursor or Gemini CLI over MCP, so generated UI and copy use the right colours, type and tone by default.
- **Global companies with offices in several countries:** one source of truth for the brand, so Berlin, Oxford and Pune ship the same voice, not three versions of it.

The benefit: fewer review rounds, on-brand output from every agent, and brand rules that are measured, not argued about.

## Partner technologies

- **Google DeepMind Gemini**
  - Live onboarding synthesis: website signals to candidate brand items, follow-up refinement, agent-guidance enhancement, Gemini-assisted judgement calls in the checker and the launch-post demo. Model set via `GEMINI_MODEL` (default `gemini-3.8-flash`), called over the Gemini REST API with a 10 s timeout, a daily call cap, per-IP rate limits and a deterministic heuristic fallback (the UI labels `SOURCE: GEMINI` vs `SOURCE: HEURISTIC` truthfully).
  - Gemini CLI agents built the application itself (see above).
- **Gradium**: brand voice. Per-brand `voice_id`, TTS ("Hear it") and STT ("Check a spoken draft") via `/api/voice`, `/api/voice/tts`, `/api/voice/catalog` (`gradium==0.6.5`). Falls back to text-only when `GRADIUM_API_KEY` is not set.
- **Tavily**: web research during onboarding. Before Gemini drafts the brand, `research_company_with_tavily()` asks Tavily's search API what the web says about the company (positioning, tagline, tone) and adds up to 5 sources to the signals Gemini sees, shown as the live step "Researching the web (Tavily)". Off when `TAVILY_API_KEY` is not set.

## Tech stack

- Python, **FastAPI** 0.115, **Uvicorn** 0.34, **Pydantic** 2.10 (strict request models, `extra="forbid"`)
- **httpx** 0.28 (website fetching with SSRF guards and IP pinning; Gemini REST calls)
- **gradium** 0.6.5 (TTS/STT), **python-multipart** (audio upload), **defusedxml** 0.7.1 (SVG allowlist sanitizer)
- Frontend: single-page vanilla HTML/CSS/JS (`app/static/`), no build step
- Persistence: JSON brand state with atomic writes (`app/state/brand_state.json`), SQLite WAL store for cross-worker rate limits
- Tests: **pytest** 8.3 with FastAPI `TestClient`

## Setup & installation

```bash
git clone https://github.com/kn-salash/qontext-brand-as-software.git
cd qontext-brand-as-software
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
# Optional (the app runs without them, using heuristics and text-only voice):
export GEMINI_API_KEY="your-api-key"
export GEMINI_MODEL="gemini-3.8-flash"
export GRADIUM_API_KEY="your-gradium-api-key"
export TAVILY_API_KEY="your-tavily-api-key"   # optional: web research during onboarding
uvicorn app.main:app --port 8000
```

Open http://localhost:8000.

## API reference

All routes are defined in `app/main.py`. Aliases are listed together.

| Method | Path | Description |
|---|---|---|
| GET | `/` | Brand Home single-page app |
| GET | `/healthz` | Health check |
| GET | `/static/*` | Static frontend assets |
| GET | `/api/presets` | List seed brand presets (Qontext, Linear, Stripe) |
| POST | `/api/presets/{preset_id}/load` | Load a preset as the active brand |
| POST | `/api/brand/reset` | Reset to the seeded Qontext brand |
| GET | `/api/brand` | Full active brand state |
| PUT | `/api/brand/meta` | Update brand metadata |
| POST | `/api/brand/{section}` | Add an item to a section (logos, colors, typography, voice, examples, rules) |
| PATCH | `/api/brand/{section}/{item_id}` | Edit an item |
| DELETE | `/api/brand/{section}/{item_id}` | Delete an item |
| POST | `/api/brand/{section}/{item_id}/accept` | Accept a proposed item |
| POST | `/api/brand/{section}/{item_id}/reject` | Reject an item |
| POST | `/api/brand/{section}/{item_id}/restore` | Undo a rejection |
| POST | `/api/brand/accept-all` | Accept all proposed items |
| POST | `/api/brand/guidance/enhance` | Gemini-enhanced agent guidance for an item (rate-limited) |
| GET | `/api/brand/versions` | List saved brand versions |
| POST | `/api/brand/versions/{version_id}/restore` | Restore a saved version |
| POST | `/api/onboard/url` | Onboard from a website URL (SSRF-safe fetch + Gemini/heuristic synthesis) |
| POST | `/api/onboard/url/stream` | Same, streaming live steps as SSE |
| POST | `/api/onboard/followup` | Refine proposals from answers to follow-up questions |
| GET | `/api/onboard/taste-check`, `/api/taste-check` | Current taste-check question |
| POST | `/api/onboard/taste-check/answer`, `/api/taste-check/answer` | Answer a taste-check question (saves a version) |
| POST | `/api/onboard/taste-check/reset` | Restart the taste check |
| GET | `/brand.json`, `/api/brand.json` | Machine-readable design tokens |
| GET | `/skill.md`, `/api/skill.md`, `/api/brand/skill.md` | Downloadable agent skill file |
| GET | `/export`, `/api/brand/export` | Export the brand (JSON / Markdown / CSS) |
| GET | `/mcp` | MCP server info |
| POST | `/mcp` | JSON-RPC 2.0 MCP: `get_brand_context`, `get_tokens`, `check_output` |
| POST | `/check`, `/api/check` | Compliance check: measured findings vs judgement calls, plus fixed content |
| POST | `/api/demo/launch-post`, `/api/demo/brand-in-action` | Brand-in-action demo: on-brand vs off-brand launch post, before/after scores |
| POST | `/api/drift/score`, `/api/drift`, `/drift` | Brand drift score for any website URL |
| GET | `/api/voice/catalog` | Gradium voice catalog |
| POST | `/api/voice/tts` | Speak text in the brand voice (Gradium TTS) |
| POST | `/api/voice` | Spoken draft to Gradium STT, compliance check, spoken review |

## Architecture

```
Browser SPA (app/static: index.html, app.js, styles.css)
        |  fetch / SSE
FastAPI app (app/main.py)
  |- Brand store: JSON state + seed presets, STATE_LOCK + atomic writes, versions
  |- Onboarding: normalize_url -> SSRF checks -> fetch_website_signals (IP-pinned)
  |              -> Gemini REST (or heuristics) -> items staged as "proposed"
  |- Compliance engine: measured rules + judgement calls (+ optional Gemini) -> fixed_content
  |- Agent surfaces: /mcp (JSON-RPC), /brand.json, /skill.md, /export
  |- Voice: Gradium STT/TTS around the compliance engine
  |- Rate limits: per-IP sliding window + daily Gemini cap (SQLite WAL)
```

## Security

Hardening done during the hackathon (see commit history):
- **SSRF** (QONTEXT-8, QONTEXT-21): `http(s)` only; hostnames DNS-resolved and rejected unless globally routable (loopback, private, link-local incl. `169.254.169.254`, CGNAT `100.64.0.0/10`, reserved); every redirect hop re-validated; the outbound connection is pinned to the validated IP to defeat DNS rebinding.
- **Stored XSS via SVG logos** (QONTEXT-9, QONTEXT-21): a `defusedxml` allowlist sanitizer drops `<script>`, `<foreignObject>`, `<set>`/`<animate*>`, all `on*` attributes, and external or `javascript:`/`data:` hrefs; logos render via `<img>` data URIs, not `innerHTML`.
- **Abuse limits** (QONTEXT-14, QONTEXT-19, QONTEXT-21): input size caps, per-IP rate limits on Gemini and voice endpoints, a daily Gemini cap, a 2 MB audio cap.
- **Input validation and state integrity** (QONTEXT-10, QONTEXT-22): strict Pydantic models (`422` on bad hex or unknown fields), locked atomic state writes.
- **Secrets** (QONTEXT-15): Gemini failures are logged with status and exception class only, never headers or the API key. No keys are committed; configure them via environment variables.

## Tests

```bash
python -m pytest -q
```

68 tests, all passing (about 11-22 s, no API keys needed; Gemini, Gradium and Tavily are mocked). They cover SSRF, the SVG sanitizer, concurrency, rate limits and a `node --check` syntax test for the frontend JS (needs Node on PATH).

---


Built from scratch at the hackathon by Gemini agents working the Queueboard queue, reviewed and tested by the team.

## What Qontext Does

Qontext turns a company's brand into a living software system that humans shape and AI agents put to work:
1. **Brand Home (`/` & `/api/brand`)**: A living workspace storing **Logos & Marks**, **Colour System**, **Typography Hierarchy**, **Tone of Voice Pillars**, **Exemplary Work & Snippets**, and **Do / Don't Guardrails**—each equipped with explicit, editable **Guidance for Agents** (`agent_guidance`).
2. **Agent-Driven URL Onboarding & One-Question-at-a-Time Taste Check (`/api/onboard/url`, `/api/onboard/url/stream`, `/api/onboard/taste-check`, `/api/onboard/taste-check/answer`, `/api/brand/versions` & `/api/onboard/followup`)**: Point Qontext at any company website URL to stream live onboarding steps (`Fetching DOM` -> `Found N colours` -> `Asking Gemini` / `Heuristic Engine` -> `Drafting voice` -> `Done`), extract HTML signals, and synthesize candidate brand items via Gemini (`GEMINI_MODEL`, default `gemini-3.8-flash`) with a deterministic heuristic fallback when no API key is configured—labeling `SOURCE: GEMINI` vs. `SOURCE: HEURISTIC` truthfully across the header engine badge and masthead source badge. After the URL scan, Qontext launches a 6-question **One-Question-at-a-Time Taste Check** (`#section-taste-check`) comparing this-or-that options with real colour swatches and live type samples—including **"Both on purpose"** and **"Not sure, leave it as a guess"**—paired with a live **"Your brand so far"** preview where every answer saves an immutable version (`v1`..`v6`) that can be restored in one click. Onboarding merges new items as `proposed` for review while preserving all `accepted` brand items, fades updated proof sections in, and surfaces 2–3 targeted follow-up questions when a site's HTML signals are weak.
3. **Brand in Action: Agent Exports, Live Compliance Checker & Launch Post Demo (`POST /mcp`, `GET /api/brand/skill.md`, `GET /brand.json`, `GET /skill.md`, `POST /check`, `POST /api/demo/launch-post`, `/api/brand/guidance/enhance`, `/api/brand/export`)**: Expose the active brand to coding and copywriting agents over JSON-RPC 2.0 MCP at `POST /mcp` (with tools `get_brand_context`, `get_tokens`, and `check_output`), a downloadable agent skill file at `GET /api/brand/skill.md` (and `/skill.md`), structured design tokens at `/brand.json`, a compliance verifier at `POST /check` (`/api/check`) that evaluates copy or HTML and returns deterministic **Measured Rule** violations vs. nuanced **Judgement Calls** with concrete fixes (`fixed_content`), and a one-click **Brand in Action Demo** (`POST /api/demo/launch-post`) where an agent drafts an on-brand launch post from the exported context alongside a deliberately off-brand draft, runs both through `/api/check`, shows side-by-side measured before/after scores (`34 → 100`) and fixes, updates the header **Off-brand issues fixed** counter, and pairs with a PLG/usage pricing hypothesis on the landing page.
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

## Connecting Agents via MCP (`/mcp`) & Downloadable Skill (`/api/brand/skill.md`)

Qontext exposes the active brand over a JSON-RPC 2.0 MCP endpoint at `POST /mcp` and as a downloadable Markdown skill at `GET /api/brand/skill.md`.

### MCP Client Configuration (Claude Code / Claude Desktop / Cursor / Gemini CLI)

Add Qontext to your MCP client config (e.g. `.mcp.json`, `.cursor/mcp.json`, or `claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "qontext-brand": {
      "type": "http",
      "url": "http://localhost:8000/mcp"
    }
  }
}
```

### Exposed MCP Tools

- `get_brand_context`: Returns the complete active brand system (company metadata, logos, colours, typography, voice pillars, examples, do/don't rules, explicit `agent_guidance`, and `skill.md`). Supports optional `section` (`"logos"`, `"colors"`, `"typography"`, `"voice"`, `"examples"`, `"rules"`) and `include_skill_md` (`true`/`false`).
- `get_tokens`: Returns structured design tokens (`colors`, `typography`, and `:root` `css_variables`). Supports optional `category` (`"all"`, `"colors"`, `"typography"`, `"css"`).
- `check_output`: Evaluates a piece of copy or HTML (`content`, optional `format` and `context`) against the active brand system—returning the exact same compliance payload as `POST /api/check` (`measured_violations`, `judgement_violations`, `score`, `passed`, and `fixed_content`).

### Quick `curl` Examples

```bash
# 1. List available MCP tools
curl -s -X POST http://localhost:8000/mcp \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'

# 2. Fetch design tokens via MCP tools/call
curl -s -X POST http://localhost:8000/mcp \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"get_tokens","arguments":{"category":"all"}}}'

# 3. Verify agent output via MCP check_output
curl -s -X POST http://localhost:8000/mcp \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"check_output","arguments":{"content":"<h1>Taste codified for every agent you run.</h1>"}}}'

# 4. Download the executable brand skill file
curl -s -O -J http://localhost:8000/api/brand/skill.md
```

## Running Tests

```bash
python -m pytest -q -x
```

## Completed Features

- **QONTEXT-1**: FastAPI backend + responsive single-page Brand Home frontend (`app/static/index.html`, `app/static/app.js`, `app/static/styles.css`). JSON-persisted brand state (`app/state/brand_state.json`) seeded from `app/data/seed_brands.json` covering logos, colours, typography, tone of voice, examples, and guardrails—each with editable agent guidance, preset switching, URL onboarding, live specimen preview, MCP/Markdown/CSS export, `GET /healthz`, and full pytest coverage in `tests/test_app.py`.
- **QONTEXT-2**: Agent onboarding from a website URL (`POST /api/onboard/url`, `POST /api/brand/{section}/{item_id}/accept`, `PATCH /api/brand/{section}/{item_id}`, and `POST /api/brand/accept-all`). Paste any company URL so Gemini (`GEMINI_MODEL`, default `gemini-3.8-flash`, with heuristic fallback) proposes colours, typography, tone of voice, and do/don't rules; users review proposed counts in the proposal review strip, filter proposed items, and accept or edit each item individually.
- **QONTEXT-3**: Brand in action API & live compliance checker (`GET /brand.json`, `GET /skill.md`, and `POST /check`). Agents fetch machine-readable tokens from `/brand.json` and frontmatter-equipped skill instructions from `/skill.md`. `POST /check` inspects copy or HTML against the active brand system, separating deterministic **measured rule** violations (off-palette hex codes, unapproved font families, ALL-CAPS headings, exclamation marks, banned buzzwords, CSS gradients) from nuanced **judgement calls** (tone of voice drift, hedging qualifiers, sentence cadence, rhetorical questions, visual coherence) with concrete fixes, human-review flags, and an auto-corrected `fixed_content` output, plus an interactive Section 07 Checker UI in Brand Home.
- **QONTEXT-5**: Non-destructive onboarding proposal staging (`merge_onboarding_proposal` in `app/main.py`) that merges extracted items as `proposed` for review without overwriting existing `accepted` brand items or curated brand metadata. Added HTML signal strength evaluation (`evaluate_signal_strength`) that asks 2–3 follow-up questions when site signals are weak, `POST /api/onboard/followup` + UI panel to refine proposals from user answers, and expanded `tests/test_app.py` covering every endpoint with mocked Gemini.
- **QONTEXT-6**: Exposed the active brand to AI agents over JSON-RPC 2.0 MCP (`POST /mcp` and `GET /mcp`) with tools `get_brand_context`, `get_tokens`, and `check_output` (returning the same compliance evaluation as `POST /api/check`), plus `GET /api/brand/skill.md` for downloading the brand's executable `skill.md` with frontmatter and `Content-Disposition` filename headers. Documented MCP client config and `curl` usage in `README.md`, wired MCP config and skill download links in the Brand Home UI, and added comprehensive pytest coverage in `tests/test_app.py`.
- **QONTEXT-7**: Built the one-click **Brand in Action Demo** (`POST /api/demo/launch-post` & `POST /api/demo/brand-in-action` in `app/main.py`, Section `08. Brand in Action Demo` tab in `app/static/index.html` and `app/static/app.js`). Synthesizes an on-brand launch post from the active exported context (`skill.md` and `brand.json`) via Gemini (`GEMINI_MODEL`, default `gemini-3.8-flash`) or instant deterministic heuristics without an API key, runs it alongside a deliberately off-brand launch draft through `/api/check`, displays side-by-side measured before/after scores (`34 → 100`) and concrete fixes, increments the header **"Off-brand issues fixed"** counter (`#issuesFixedCounterBadge`), and adds a 3-tier GTM pricing hypothesis (`#section-pricing`) on the landing page.
- **QONTEXT-8**: SSRF hardening on `/api/onboard/url` and `normalize_url` (`_validate_public_hostname`, `_validate_ip_address`, and manual redirect inspection in `fetch_website_signals`). Enforces `http(s)` only, resolves hostnames via DNS, rejects `localhost`, loopback (`127.0.0.1`, `::1`), private (`10.x`, `172.16.x`, `192.168.x`), link-local (`169.254.169.254`), and reserved IPs with HTTP `422` before any network request is sent, re-validates every redirect hop, and displays inline validation errors in the onboarding UI (`#onboardErrorBanner`).
- **QONTEXT-9**: Stored XSS remediation for logo SVGs. Added `sanitize_svg` in `app/main.py` applied on logo creation (`POST /api/brand/logos`), updates (`PATCH /api/brand/logos/{id}`), onboarding proposal normalization, and state load to strip `<script>`, `<foreignObject>`, all `on*` event handler attributes, and `javascript:`/`data:`/external `href`/`xlink:href` attributes while preserving valid vector geometry and local `#fragment` references. Updated `renderLogos()` and `renderLiveSpecimen()` in `app/static/app.js` to render logos via `<img src='data:image/svg+xml;utf8,...'>` instead of injecting raw SVG markup into `innerHTML`.
- **QONTEXT-10**: Atomic state persistence and stricter field validation. Added a process-wide reentrant lock (`STATE_LOCK`) around all `load -> modify -> save` cycles, atomic writes via `tempfile.mkstemp` + `os.fsync` + `os.replace`, and error logging + HTTP `500` on corrupted state JSON instead of silently reseeding. Added Pydantic validation returning HTTP `422` for out-of-range `confidence` (`0..1`), blank `name` or `company_name`, text fields over 2,000 characters, and SVG payloads over 50KB, backed by a 16-writer + 8-reader threaded `TestClient` concurrency test suite.
- **QONTEXT-11**: Seeded Qontext's own brand (`qontext-ai`, H1 `Qontext`) on startup/reset, auto-reseeded any legacy loopback/private `127.0.0.1` (`127`) state on load (`_is_legacy_loopback_brand_state` in `app/main.py`), kept the preset dropdown (`#presetSelect`) and reset action (`#resetBrandBtn`) in sync with the active brand in `app/static/app.js`, and ensured fixed `/api/brand/*` routes (including `POST /api/brand/accept-all`) are registered above `/api/brand/{section}` and return HTTP `200`.
- **QONTEXT-12**: Added live streaming onboarding trace (`POST /api/onboard/url/stream` SSE + `_iter_onboarding_pipeline` in `app/main.py` and `runLiveOnboardingStream` in `app/static/app.js`). Submitting a URL clears the old `#agentStepsList` trace immediately, appends progressive step lines (`Fetching DOM` -> `Found N colours` -> `Asking Gemini` / `Heuristic Engine` -> `Drafting voice` -> `Done`, >=5 lines for `stripe.com`), fades proof sheet sections in (`.trace-step-fade-in`, `.section-fade-in`), and synchronizes `#brandSourceBadge` and `#geminiStatusBadge` so `SOURCE: GEMINI` vs. `SOURCE: HEURISTIC` is labeled truthfully.
- **QONTEXT-13**: Fixed export modal counts (`build_brand_json_payload` in `app/main.py` and `computeExportCounts` in `app/static/app.js`) so the export footer reports accurate non-zero section counts across all presets (including proposed items on Linear and Stripe), styled `#exportCodeOutput` with `white-space: pre-wrap` and internal vertical scroll so code never clips, wired `Escape` key and backdrop click to close open modals with `aria-label="Close modal"` (`✕ Close`), updated every card's reject button to `aria-label="Reject item"` (`✕ Reject`) with a 5-second **Undo** toast (`POST /api/brand/{section}/{item_id}/restore`), and stacked `.booth-header-inner` and `.booth-toolbar` vertically at `390px` phone widths (`@media (max-width: 40rem)`) so nothing clips.
- **QONTEXT-14**: Input size caps, Gemini endpoint rate limiting, daily quota fallback, and onboarding URL caching. Enforced explicit `max_length` constraints (`url` 2,048 chars, `notes` 2,000 chars, `context` 1,000 chars), a per-IP sliding-window limit of 10 requests/minute on `/api/onboard/url`, `/api/onboard/followup`, and `/api/brand/guidance/enhance` (returning HTTP `429` on the 11th call without invoking Gemini), a daily Gemini call cap (`DAILY_GEMINI_CAP`) that gracefully falls back to deterministic heuristics, and canonical normalized-URL caching (`_ONBOARD_URL_CACHE`) to prevent duplicate Gemini onboarding calls.
- **QONTEXT-15**: Replaced silent `except Exception: return None` handlers in Gemini REST callers (`call_gemini_for_onboarding`, `call_gemini_for_guidance`, `call_gemini_for_brand_check`, and `call_gemini_for_demo_launch_posts`) with structured `_log_gemini_failure` warnings recording operation, model, HTTP status code, and exception class without ever logging headers or `GEMINI_API_KEY`, and surfaced truthful `gemini`/`heuristic` source badges (`source_badge`, `#brandSourceBadge`, `#onboardSourceBadge`, `#proposalSourceBadge`, `#geminiStatusBadge`).
- **QONTEXT-16**: Added a **Free Brand Drift Score from Any Website URL** (`POST /api/drift/score`, `POST /api/drift`, and `#section-drift-score` in `app/static/index.html` and `app/static/app.js`). Without an account, users paste any website URL (fetched through the SSRF-safe `normalize_url` + `fetch_website_signals` pipeline) to receive one big drift score (`0..100` plus alignment percentage) measuring how far the target site drifts from the stored brand, the top 5 ranked deviations (observed signal vs. stored brand rule with concrete fixes), and one-click **"Fix it → Onboard & Stage Fixes"** into live URL onboarding—working deterministically on the Qontext preset without a Gemini key and enriched by Gemini when `GEMINI_API_KEY` is configured.
- **QONTEXT-17**: Turned onboarding into a **One-Question-at-a-Time Taste Check** (`GET /api/onboard/taste-check`, `POST /api/onboard/taste-check/answer`, `POST /api/onboard/taste-check/reset`, `GET /api/brand/versions`, `POST /api/brand/versions/{version_id}/restore`, and `#section-taste-check` in `app/static/index.html` and `app/static/app.js`). After a URL scan, Qontext asks 6 this-or-that questions one at a time with real colour swatches and live typography samples, including **"Both on purpose"** (`both`) and **"Not sure, leave it as a guess"** (`guess`), updates a live **"Your brand so far"** preview (`brand_so_far`), and saves a restorable version (`v1`..`v6`) on every answer so the entire flow completes in under a minute.
- **QONTEXT-18**: Separated **Measured Findings** (`measured_findings` / `measured_violations`: colour, font, size, banned words — marked `auto_fixable: true`) from **Judgement Calls** (`judgement_calls` / `judgement_violations`: tone, hierarchy — scored with a `0.00..1.00` `confidence`) in `POST /api/check` (`POST /check`) and the Section 07 Proofing Booth Checker UI. Any finding with `confidence < 0.6` (`confidence_threshold: 0.6`) is automatically routed to a human reviewer (`routed_to_person: true`, `sent_to_person` queue, and `#sentToPersonQueueBox` UI tray), and the UI renders an interactive **Before / After Auto-Fix Slider** (`#autoFixBeforeAfterSlider` & `#autoFixSplitViewport`) comparing original input against the auto-fixed output.
- **QONTEXT-19**: Gradium brand voice (`gradium==0.6.5` + REST STT/TTS). Added editable per-brand `voice_id` stored in brand JSON and seed presets (`app/data/seed_brands.json`), `GET /api/voice/catalog`, `POST /api/voice/tts` (**"Hear it"** on any tone-of-voice pillar, exemplar snippet, tagline, or fixed copy), and `POST /api/voice` (**"Check a spoken draft"** via browser `MediaRecorder` push-to-talk up to 30 s / 2 MB -> Gradium STT -> `/api/check` compliance engine -> spoken reply via Gradium TTS). Enforced a 2 MB audio size cap (`413`), 10 voice turns/min per-IP rate limiting (`429`), and graceful text-only fallback with a visible UI notice when `GRADIUM_API_KEY` is missing or Gradium is unavailable.
- **QONTEXT-20**: Restyled Qontext as a **Print Proofing Booth** (`app/static/styles.css`, `app/static/index.html`, `app/static/app.js`). Defined the booth palette (`--booth: #e4e4e3`, `--sheet: #ffffff`, `--ink: #000000`, `--graphite: #444444`, `--hair: #c4c4c2`, `--magenta: #c4006a`, `--magenta-bright: #ec008c`, `--cyan: #00678a`, `--cyan-bright: #00aeef`, `--yellow: #ffd900`, `--pass: #006b39`) once on `:root` and used only those tokens across CSS and HTML. Loaded **Archivo** (`font-display: swap` + system fallbacks) with stretched display headings (`125%`, weight `850`, `-0.025em`, `0.94` line-height) and section headings (`118%`, weight `750`, `1.1` line-height), fluid `clamp()` root sizing, `2px` (`0.125rem`) radius and `2px solid` ink borders, `>=44px` (`2.75rem`) control heights, `3px` cyan focus rings, `prefers-reduced-motion`, proof-mark compliance results (magenta violations, pass green passes, yellow highlighter on offending text), desktop dual-scroll panels, and single-column `16px` gutter phone layout with zero horizontal overflow at `390px`.
- **QONTEXT-21**: Hardened SVG sanitization, SSRF IP pinning, cross-worker rate limiting, and frontend JS syntax verification:
  1. **Allowlist SVG Parser (`defusedxml==0.7.1`)**: Replaced regex SVG stripping in `sanitize_svg` with a strict `defusedxml` allowlist parser that keeps only safe vector elements and attributes, drops all `on*` event attributes (including `<svg/onload=alert(1)>`), `<set>`, `<animate*>`, `<foreignObject>`, `<script>`, external `href`/`xlink:href` URLs, and `javascript:`/`data:` URLs, and re-sanitizes stored logos on load before serving `/brand.json`, `/export`, `/skill.md`, and `/mcp`.
  2. **SSRF Non-Global IP Rejection & DNS Rebinding Pinning**: Updated `_validate_ip_address` to reject any address where `not ip_obj.is_global` (including CGNAT `100.64.0.0/10` such as `http://100.64.0.1/`, both directly and after redirects), added `_PinnedIPSyncBackend` in `fetch_website_signals` so outbound connections pin the exact validated IP with zero second DNS resolution, and auto-reseeded state containing any staged `100.64.0.1` proposal.
  3. **CF-Connecting-IP Cross-Worker Rate Limiting & Threadpool Execution**: Keyed `_get_client_ip` on `CF-Connecting-IP` (falling back to `X-Forwarded-For`, `X-Real-IP`, and client host), backed per-IP and daily rate limits with a cross-worker SQLite WAL store (`app/state/rate_limits.sqlite3`), ran compliance/Gemini calls in `/mcp` and `/api/voice` via `run_in_threadpool`, and added a pytest check running `node --check` on every `.js` file in `app/static/`.
- **QONTEXT-22**: Strict input validation, fast launch-post demo, and isolated pytest configuration:
  1. **Strict Hex & Extra-Field Validation (`422`)**: Added `extra="forbid"` across request models, strict 6-digit `#RRGGBB` hex validation (`_normalize_strict_hex`), and section-specific field allowlists (`SECTION_ALLOWED_FIELDS` / `SECTION_REQUIRED_CREATE_FIELDS`) so invalid hex codes (e.g. `POST /api/brand/colors {"hex":"not-a-hex"}`) and unknown/cross-section/empty payloads (e.g. `POST /api/brand/rules` with unknown fields) return HTTP `422` instead of silently substituting `#0B0C0E` or creating placeholder items.
  2. **Fast Launch-Post Demo (`< 10s` Gemini Cap & Instant Heuristic Check)**: Capped Gemini REST calls at `GEMINI_TIMEOUT_SECONDS = 10.0`, routed `POST /api/demo/launch-post` compliance checks through the instant deterministic heuristic path (`use_gemini=False`) so the demo performs at most one Gemini call instead of four sequential calls, and aligned the UI and documentation with the measured `34 → 100` before/after score transition.
  3. **Clean-Clone Pytest Config & `tmp_path` State Isolation**: Added `pyproject.toml` (`[tool.pytest.ini_options] pythonpath = ["."]`) and `tests/conftest.py` so `python -I -m pytest -q` works from a clean clone, with every test isolated to `tmp_path`.