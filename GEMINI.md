# GEMINI.md: build rules (read before every task)

You are building this hackathon app **from scratch**, one Queueboard card at a time. The brief is in README.md
and brief/brief.jpeg. A harness runs you, then runs the checks below, then commits and pushes. Judges score
technical quality, user experience and creativity, so the result must work and look good.

## Stack (do not change)
- Python 3.12, FastAPI, uvicorn. Entry point `app/main.py` exposes `app`.
- Dependencies in `requirements.txt` with pinned versions.
- Frontend: static files in `app/static/` served by FastAPI (`index.html` + JS + CSS). No Node, no build step.
  Tailwind via its CDN script is allowed. Must be responsive and look polished, not like a template.
- Seed/mock data as JSON under `app/data/`. Runtime state under `app/state/` (gitignored) or SQLite there.

## Required
- `GET /healthz` returns `{"ok": true}`. `GET /` serves the UI.
- AI features call Gemini over REST: `POST https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent`
  with header `x-goog-api-key: $GEMINI_API_KEY`; model from env `GEMINI_MODEL` (default `gemini-3.8-flash`).
  The app must still start and work in a reduced way without the key. Never hard-code, log or print keys.
- Tests in `tests/` with pytest + `fastapi.testclient.TestClient`, covering every endpoint you add. Mock Gemini in tests.

## Checks the harness runs (all must pass)
1. `pip install -r requirements.txt pytest httpx`
2. `python -m pytest -q -x`
3. start `uvicorn app.main:app` → `GET /healthz` and `GET /` return 200

## Work rules
- Only touch files inside this repository. Never run `git`, `sudo`, or long-running servers.
- Never weaken or delete tests to make checks pass.
- Keep README.md current: what the app does, how to run it, which features are done.
