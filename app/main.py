from __future__ import annotations

import copy
import html
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
STATE_DIR = BASE_DIR / "state"
STATIC_DIR = BASE_DIR / "static"

SEED_FILE = DATA_DIR / "seed_brands.json"
STATE_FILE = STATE_DIR / "brand_state.json"

app = FastAPI(
    title="Qontext — Brand as Software",
    description="Agent-driven brand onboarding and living design system platform",
    version="0.2.0",
)

STATIC_DIR.mkdir(parents=True, exist_ok=True)
STATE_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

VALID_SECTIONS = {"colors", "typography", "voice", "rules"}
VALID_STATUSES = {"proposed", "accepted", "rejected"}


class OnboardRequest(BaseModel):
    url: str = Field(..., min_length=1, description="Company website URL to inspect")
    notes: str | None = Field(default=None, description="Optional design notes or context")
    fetch_live: bool = Field(default=True, description="Whether to attempt fetching the live website HTML")


class BrandMetaUpdate(BaseModel):
    company_name: str | None = None
    url: str | None = None
    tagline: str | None = None
    summary: str | None = None


class ItemUpdateRequest(BaseModel):
    name: str | None = None
    hex: str | None = None
    role: str | None = None
    usage: str | None = None
    confidence: float | None = None
    family: str | None = None
    fallback: str | None = None
    weight: str | None = None
    scale: str | None = None
    pillar: str | None = None
    description: str | None = None
    example: str | None = None
    category: str | None = None
    do: str | None = None
    dont: str | None = None
    status: str | None = None


class BulkAcceptRequest(BaseModel):
    section: str | None = Field(default=None, description="Optional section to accept; if omitted, accepts all")


def _load_seed_presets() -> list[dict[str, Any]]:
    if not SEED_FILE.exists():
        return []
    with SEED_FILE.open("r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get("presets", [])


def _default_brand_state() -> dict[str, Any]:
    presets = _load_seed_presets()
    if presets:
        initial = copy.deepcopy(presets[0])
        initial["onboarding_source"] = "seed"
        initial["agent_steps"] = [
            "Loaded Qontext reference brand system from seed",
            "Ready for URL onboarding or item-by-item refinement",
        ]
        return initial
    return {
        "id": "default",
        "url": "https://qontext.ai",
        "company_name": "Qontext",
        "tagline": "Brand as Software",
        "summary": "Living brand and design system for humans and AI agents.",
        "onboarding_source": "seed",
        "agent_steps": [],
        "colors": [],
        "typography": [],
        "voice": [],
        "rules": [],
    }


def load_brand_state() -> dict[str, Any]:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if STATE_FILE.exists():
        try:
            with STATE_FILE.open("r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    state = _default_brand_state()
    save_brand_state(state)
    return state


def save_brand_state(state: dict[str, Any]) -> dict[str, Any]:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with STATE_FILE.open("w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    return state


def normalize_url(raw_url: str) -> str:
    cleaned = raw_url.strip()
    if not cleaned:
        raise ValueError("URL cannot be empty")
    if not re.match(r"^https?://", cleaned, re.IGNORECASE):
        cleaned = "https://" + cleaned
    parsed = urlparse(cleaned)
    if not parsed.netloc or "." not in parsed.netloc and parsed.hostname != "localhost":
        raise ValueError("Please enter a valid website URL (e.g. https://stripe.com)")
    return cleaned


def extract_signals_from_html(raw_html: str, url: str) -> dict[str, Any]:
    title_match = re.search(r"<title[^>]*>(.*?)</title>", raw_html, re.IGNORECASE | re.DOTALL)
    title = html.unescape(title_match.group(1).strip()) if title_match else ""

    desc_match = re.search(
        r'<meta[^>]+name=["\']description["\'][^>]+content=["\'](.*?)["\']',
        raw_html,
        re.IGNORECASE | re.DOTALL,
    )
    if not desc_match:
        desc_match = re.search(
            r'<meta[^>]+content=["\'](.*?)["\'][^>]+name=["\']description["\']',
            raw_html,
            re.IGNORECASE | re.DOTALL,
        )
    description = html.unescape(desc_match.group(1).strip()) if desc_match else ""

    theme_match = re.search(
        r'<meta[^>]+name=["\']theme-color["\'][^>]+content=["\'](.*?)["\']',
        raw_html,
        re.IGNORECASE,
    )
    theme_color = theme_match.group(1).strip() if theme_match else ""

    hex_matches = re.findall(r"#(?:[0-9a-fA-F]{6})\b", raw_html)
    seen_hex: list[str] = []
    if theme_color and re.match(r"^#[0-9a-fA-F]{6}$", theme_color):
        seen_hex.append(theme_color.upper())
    for h in hex_matches:
        up = h.upper()
        if up not in seen_hex:
            seen_hex.append(up)
        if len(seen_hex) >= 8:
            break

    font_matches = re.findall(r"font-family\s*:\s*([^;}{]+)", raw_html, re.IGNORECASE)
    google_font_matches = re.findall(r"fonts\.googleapis\.com/css2\?family=([^&\"']+)", raw_html, re.IGNORECASE)
    fonts: list[str] = []
    for gf in google_font_matches:
        family_name = gf.split(":")[0].replace("+", " ").strip()
        if family_name and family_name not in fonts:
            fonts.append(family_name)
    for fm in font_matches:
        primary_font = fm.split(",")[0].strip(" \"'")
        if (
            primary_font
            and len(primary_font) < 32
            and not primary_font.startswith("var(")
            and primary_font.lower() not in {"inherit", "sans-serif", "serif", "monospace"}
            and primary_font not in fonts
        ):
            fonts.append(primary_font)
        if len(fonts) >= 5:
            break

    headings = re.findall(r"<h[12][^>]*>(.*?)</h[12]>", raw_html, re.IGNORECASE | re.DOTALL)
    clean_headings: list[str] = []
    for h in headings[:5]:
        text = re.sub(r"<[^>]+>", " ", h)
        text = html.unescape(re.sub(r"\s+", " ", text)).strip()
        if text and len(text) > 3:
            clean_headings.append(text[:140])

    return {
        "url": url,
        "title": title[:160],
        "description": description[:300],
        "detected_hex_colors": seen_hex,
        "detected_fonts": fonts,
        "sample_headings": clean_headings,
    }


def fetch_website_signals(url: str, allow_network: bool = True) -> dict[str, Any]:
    if not allow_network:
        return {"url": url, "fetched": False}
    try:
        headers = {
            "User-Agent": "QontextBrandAgent/1.0 (+https://qontext.ai)",
            "Accept": "text/html,application/xhtml+xml",
        }
        with httpx.Client(timeout=4.0, follow_redirects=True) as client:
            resp = client.get(url, headers=headers)
            if resp.status_code < 400 and resp.text:
                signals = extract_signals_from_html(resp.text[:80000], url)
                signals["fetched"] = True
                return signals
    except Exception:
        pass
    return {"url": url, "fetched": False}


def _extract_json_block(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def _normalize_proposal_payload(payload: dict[str, Any], url: str, source: str, steps: list[str]) -> dict[str, Any]:
    parsed = urlparse(url)
    host = (parsed.hostname or "brand.com").replace("www.", "")
    default_company = host.split(".")[0].replace("-", " ").title()

    colors = []
    for idx, c in enumerate(payload.get("colors", [])[:6], start=1):
        hex_val = str(c.get("hex", "#0B0C0E")).strip().upper()
        if not re.match(r"^#[0-9A-F]{6}$", hex_val):
            hex_val = "#0B0C0E"
        colors.append(
            {
                "id": str(c.get("id") or f"col-{uuid.uuid4().hex[:6]}-{idx}"),
                "name": str(c.get("name") or f"Brand Swatch {idx}"),
                "hex": hex_val,
                "role": str(c.get("role") or "Brand Token"),
                "usage": str(c.get("usage") or "Apply consistently across surfaces and components."),
                "confidence": float(c.get("confidence", 0.92)),
                "status": c.get("status") if c.get("status") in VALID_STATUSES else "proposed",
            }
        )

    typography = []
    for idx, t in enumerate(payload.get("typography", [])[:4], start=1):
        typography.append(
            {
                "id": str(t.get("id") or f"typ-{uuid.uuid4().hex[:6]}-{idx}"),
                "role": str(t.get("role") or "Display & Headlines"),
                "family": str(t.get("family") or "Inter"),
                "fallback": str(t.get("fallback") or "system-ui, sans-serif"),
                "weight": str(t.get("weight") or "500 / 600"),
                "scale": str(t.get("scale") or "2.5rem / 1.15 line-height / -0.02em tracking"),
                "usage": str(t.get("usage") or "Use for structural headings and primary UI labels."),
                "status": t.get("status") if t.get("status") in VALID_STATUSES else "proposed",
            }
        )

    voice = []
    for idx, v in enumerate(payload.get("voice", [])[:4], start=1):
        voice.append(
            {
                "id": str(v.get("id") or f"voi-{uuid.uuid4().hex[:6]}-{idx}"),
                "pillar": str(v.get("pillar") or "Direct Clarity"),
                "description": str(v.get("description") or "Lead with concrete outcomes and crisp terminology."),
                "example": str(v.get("example") or "Built for teams that care about precision at scale."),
                "status": v.get("status") if v.get("status") in VALID_STATUSES else "proposed",
            }
        )

    rules = []
    for idx, r in enumerate(payload.get("rules", [])[:6], start=1):
        rules.append(
            {
                "id": str(r.get("id") or f"rul-{uuid.uuid4().hex[:6]}-{idx}"),
                "category": str(r.get("category") or "Brand Guardrail"),
                "do": str(r.get("do") or "Follow defined token hierarchy and concise sentence-case copy."),
                "dont": str(r.get("dont") or "Never invent off-palette accents or use generic filler phrases."),
                "status": r.get("status") if r.get("status") in VALID_STATUSES else "proposed",
            }
        )

    return {
        "id": str(payload.get("id") or host.replace(".", "-")),
        "url": url,
        "company_name": str(payload.get("company_name") or default_company),
        "tagline": str(
            payload.get("tagline")
            or f"Codified brand and design system extracted from {host}."
        ),
        "summary": str(
            payload.get("summary")
            or f"Agent-synthesized visual identity, typographic hierarchy, tone of voice, and do/don't rules for {host}."
        ),
        "onboarding_source": source,
        "agent_steps": steps,
        "colors": colors,
        "typography": typography,
        "voice": voice,
        "rules": rules,
    }


def call_gemini_for_onboarding(
    url: str,
    signals: dict[str, Any],
    notes: str | None = None,
) -> dict[str, Any] | None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None

    model = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    prompt = (
        "You are Qontext's Brand System Architect Agent. Analyze the target company website URL and observed signals, "
        "then propose a complete, opinionated brand & design system JSON object.\n\n"
        f"Target URL: {url}\n"
        f"Observed HTML Signals: {json.dumps(signals)}\n"
        f"Additional User Context: {notes or 'None'}\n\n"
        "Return ONLY valid JSON matching this exact structure (no markdown fences, no commentary):\n"
        "{\n"
        '  "company_name": "Company Name",\n'
        '  "tagline": "One-sentence positioning statement",\n'
        '  "summary": "Concise synthesis of visual aesthetic and design language",\n'
        '  "colors": [\n'
        '    {"name": "Color Name", "hex": "#112233", "role": "Primary Canvas / Accent / Ink", "usage": "Precise usage instruction", "confidence": 0.95}\n'
        "  ],\n"
        '  "typography": [\n'
        '    {"role": "Display & Headlines", "family": "Font Family", "fallback": "sans-serif", "weight": "600", "scale": "3rem / 1.1 line-height / -0.02em tracking", "usage": "Where and how to apply"}\n'
        "  ],\n"
        '  "voice": [\n'
        '    {"pillar": "Voice Pillar Title", "description": "How the brand speaks and why", "example": "A concrete example sentence in this voice"}\n'
        "  ],\n"
        '  "rules": [\n'
        '    {"category": "Typography / Colour / Voice / Layout", "do": "Specific actionable DO instruction", "dont": "Specific actionable DONT guardrail"}\n'
        "  ]\n"
        "}\n"
        "Provide 4-5 colors, 3 typography roles, 3 voice pillars, and 4 do/don't rules."
    )

    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.4,
            "responseMimeType": "application/json",
        },
    }

    try:
        with httpx.Client(timeout=18.0) as client:
            resp = client.post(
                endpoint,
                headers={
                    "x-goog-api-key": api_key,
                    "Content-Type": "application/json",
                },
                json=body,
            )
            resp.raise_for_status()
            data = resp.json()
            candidates = data.get("candidates", [])
            if not candidates:
                return None
            parts = candidates[0].get("content", {}).get("parts", [])
            if not parts or "text" not in parts[0]:
                return None
            parsed = _extract_json_block(parts[0]["text"])
            return parsed
    except Exception:
        return None


def build_heuristic_proposal(url: str, signals: dict[str, Any], notes: str | None = None) -> dict[str, Any]:
    parsed = urlparse(url)
    host = (parsed.hostname or "company.com").lower().replace("www.", "")

    for preset in _load_seed_presets():
        preset_host = (urlparse(preset["url"]).hostname or "").lower().replace("www.", "")
        if host == preset_host or host in preset_host or preset_host in host:
            cloned = copy.deepcopy(preset)
            cloned["url"] = url
            for sec in VALID_SECTIONS:
                for item in cloned.get(sec, []):
                    item["status"] = "proposed"
            return cloned

    brand_slug = host.split(".")[0]
    company_name = signals.get("title", "").split("—")[0].split("|")[0].split("-")[0].strip()
    if not company_name or len(company_name) > 36:
        company_name = brand_slug.replace("-", " ").replace("_", " ").title() or "Acme Labs"

    palettes = [
        ("#0F172A", "Midnight Slate", "#F8FAFC", "Porcelain Mist", "#2563EB", "Cobalt Signal", "#475569", "Steel Neutral"),
        ("#0B0D0E", "Carbon Obsidian", "#F6F5F2", "Warm Paper", "#E11D48", "Crimson Pulse", "#52525B", "Zinc Muted"),
        ("#052E16", "Deep Forest", "#F4FBF7", "Mint Alabaster", "#10B981", "Emerald Vector", "#3F6251", "Sage Neutral"),
        ("#18181B", "Graphite Core", "#FAFAFA", "Pure Studio", "#7C3AED", "Violet Electric", "#71717A", "Ash Slate"),
    ]
    palette_idx = sum(ord(c) for c in host) % len(palettes)
    p_dark, p_dark_name, p_light, p_light_name, p_acc, p_acc_name, p_mut, p_mut_name = palettes[palette_idx]

    detected_hex = signals.get("detected_hex_colors") or []
    if len(detected_hex) >= 1:
        p_acc = detected_hex[0]
        p_acc_name = f"{company_name} Signature Accent"
    if len(detected_hex) >= 2:
        p_dark = detected_hex[1]
        p_dark_name = f"{company_name} Primary Ink"

    detected_fonts = signals.get("detected_fonts") or []
    heading_font = detected_fonts[0] if len(detected_fonts) >= 1 else "Plus Jakarta Sans"
    body_font = detected_fonts[1] if len(detected_fonts) >= 2 else "Inter"

    tagline = signals.get("description") or (
        signals.get("sample_headings")[0] if signals.get("sample_headings") else ""
    )
    if not tagline:
        tagline = f"Modern product experience and design system for {company_name}."

    summary_extra = f" Incorporates user guidance: {notes.strip()}." if notes and notes.strip() else ""

    return {
        "company_name": company_name,
        "tagline": tagline,
        "summary": (
            f"Synthesized from {host}: high-contrast structural surfaces anchored by {p_dark} and {p_light}, "
            f"accented with {p_acc} and paired with {heading_font} typography.{summary_extra}"
        ),
        "colors": [
            {
                "name": p_dark_name,
                "hex": p_dark,
                "role": "Primary Ink & Dark Surface",
                "usage": "Headlines, primary navigation bars, and high-contrast dark containers.",
                "confidence": 0.96,
                "status": "proposed",
            },
            {
                "name": p_light_name,
                "hex": p_light,
                "role": "Primary Canvas Background",
                "usage": "Default page background and breathing room around content blocks.",
                "confidence": 0.95,
                "status": "proposed",
            },
            {
                "name": p_acc_name,
                "hex": p_acc,
                "role": "Brand Accent & Primary CTA",
                "usage": "Reserve for primary interactive buttons, active indicators, and key highlights (<10% surface area).",
                "confidence": 0.94,
                "status": "proposed",
            },
            {
                "name": p_mut_name,
                "hex": p_mut,
                "role": "Secondary Copy & Borders",
                "usage": "Supporting descriptions, captions, metadata, and subtle 1px dividers.",
                "confidence": 0.91,
                "status": "proposed",
            },
        ],
        "typography": [
            {
                "role": "Display & Headlines",
                "family": heading_font,
                "fallback": "system-ui, -apple-system, sans-serif",
                "weight": "600 / 700",
                "scale": "2.75rem / 1.12 line-height / -0.025em tracking",
                "usage": f"Hero statements and primary section headings across {company_name} properties.",
                "status": "proposed",
            },
            {
                "role": "UI & Longform Body",
                "family": body_font,
                "fallback": "system-ui, sans-serif",
                "weight": "400 / 500",
                "scale": "1.0rem / 1.6 line-height / -0.01em tracking",
                "usage": "Paragraph copy, form controls, navigation links, and data tables.",
                "status": "proposed",
            },
            {
                "role": "Technical Tokens & Specs",
                "family": "JetBrains Mono",
                "fallback": "monospace",
                "weight": "500",
                "scale": "0.8125rem / 1.45 line-height / 0em tracking",
                "usage": "Code snippets, version tags, API keys, and numeric metrics.",
                "status": "proposed",
            },
        ],
        "voice": [
            {
                "pillar": "Concrete & Practitioner-First",
                "description": f"Speak directly to builders and decision-makers using {company_name}'s domain vocabulary without fluff.",
                "example": f"{company_name} turns complex workflows into deterministic, reliable outcomes.",
                "status": "proposed",
            },
            {
                "pillar": "Confident Restraint",
                "description": "Let product evidence and clear metrics carry the narrative instead of hype adjectives.",
                "example": "Ship on-brand interfaces in seconds, backed by verifiable design tokens.",
                "status": "proposed",
            },
            {
                "pillar": "Structured Momentum",
                "description": "Start sentences with active verbs and keep paragraphs under three lines for scannability.",
                "example": "Connect your domain, review proposed tokens, and publish directly to your agents.",
                "status": "proposed",
            },
        ],
        "rules": [
            {
                "category": "Colour Discipline",
                "do": f"Anchor 85% of every viewport in {p_light} and {p_dark}, reserving {p_acc} strictly for focal actions.",
                "dont": f"Never combine {p_acc} with competing neon hues or place low-contrast text over coloured fills.",
                "status": "proposed",
            },
            {
                "category": "Typographic Hierarchy",
                "do": f"Set {heading_font} headlines in sentence case with tight tracking (-0.025em) and clear size contrast.",
                "dont": "Never set full sentences in ALL CAPS or center-align body copy longer than two lines.",
                "status": "proposed",
            },
            {
                "category": "Tone of Voice",
                "do": "State capabilities with specific numbers, mechanisms, and clear user outcomes.",
                "dont": "Avoid generic AI clichés ('supercharge', 'unleash', 'next-gen magic') or multiple exclamation points.",
                "status": "proposed",
            },
            {
                "category": "Component Surfaces",
                "do": "Separate cards and panels using 1px structural hairlines and consistent 24px internal padding.",
                "dont": "Do not stack heavy blurred drop-shadows or mix inconsistent border radii inside the same view.",
                "status": "proposed",
            },
        ],
    }


@app.get("/healthz")
def healthz() -> dict[str, bool]:
    return {"ok": True}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/presets")
def get_presets() -> dict[str, Any]:
    presets = _load_seed_presets()
    return {
        "presets": [
            {
                "id": p["id"],
                "url": p["url"],
                "company_name": p["company_name"],
                "tagline": p["tagline"],
            }
            for p in presets
        ]
    }


@app.get("/api/brand")
def get_brand() -> dict[str, Any]:
    state = load_brand_state()
    return {
        "brand": state,
        "gemini_configured": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
        "gemini_model": os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"),
    }


@app.put("/api/brand/meta")
def update_brand_meta(req: BrandMetaUpdate) -> dict[str, Any]:
    state = load_brand_state()
    if req.company_name is not None:
        state["company_name"] = req.company_name.strip()
    if req.url is not None:
        state["url"] = normalize_url(req.url)
    if req.tagline is not None:
        state["tagline"] = req.tagline.strip()
    if req.summary is not None:
        state["summary"] = req.summary.strip()
    save_brand_state(state)
    return {"brand": state}


@app.post("/api/onboard/url")
def onboard_from_url(req: OnboardRequest) -> dict[str, Any]:
    try:
        normalized_url = normalize_url(req.url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    steps: list[str] = [f"Normalized target URL to {normalized_url}"]
    signals = fetch_website_signals(normalized_url, allow_network=req.fetch_live)
    if signals.get("fetched"):
        steps.append(
            f"Inspected live HTML DOM (found {len(signals.get('detected_hex_colors', []))} hex tokens, "
            f"{len(signals.get('detected_fonts', []))} font declarations)"
        )
    else:
        steps.append("Analyzed domain fingerprint and design heuristics")

    gemini_payload = call_gemini_for_onboarding(normalized_url, signals, notes=req.notes)
    if gemini_payload:
        model_name = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
        steps.append(f"Synthesized colours, typography, voice & do/don't guardrails via Gemini ({model_name})")
        source = "gemini"
        raw_proposal = gemini_payload
    else:
        steps.append("Synthesized colours, typography, voice & do/don't guardrails via Qontext Brand Heuristic Engine")
        source = "heuristic"
        raw_proposal = build_heuristic_proposal(normalized_url, signals, notes=req.notes)

    proposal = _normalize_proposal_payload(raw_proposal, normalized_url, source, steps)
    save_brand_state(proposal)
    return {
        "brand": proposal,
        "source": source,
        "signals": signals,
        "steps": steps,
    }


def _find_section_and_item(state: dict[str, Any], section: str, item_id: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if section not in VALID_SECTIONS:
        raise HTTPException(status_code=400, detail=f"Invalid section '{section}'. Must be one of {sorted(VALID_SECTIONS)}")
    items: list[dict[str, Any]] = state.get(section, [])
    for item in items:
        if item.get("id") == item_id:
            return items, item
    raise HTTPException(status_code=404, detail=f"Item '{item_id}' not found in section '{section}'")


@app.patch("/api/brand/{section}/{item_id}")
def update_section_item(section: str, item_id: str, req: ItemUpdateRequest) -> dict[str, Any]:
    state = load_brand_state()
    _, item = _find_section_and_item(state, section, item_id)

    updates = req.model_dump(exclude_none=True)
    if "status" in updates and updates["status"] not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail=f"Invalid status '{updates['status']}'")
    if "hex" in updates:
        hex_val = updates["hex"].strip().upper()
        if not hex_val.startswith("#"):
            hex_val = "#" + hex_val
        if not re.match(r"^#[0-9A-F]{6}$", hex_val):
            raise HTTPException(status_code=422, detail="Hex colour must be a 6-digit hex code like #FF4F1F")
        updates["hex"] = hex_val

    for k, v in updates.items():
        item[k] = v.strip() if isinstance(v, str) else v

    save_brand_state(state)
    return {"item": item, "brand": state}


@app.post("/api/brand/{section}")
def add_section_item(section: str, req: ItemUpdateRequest) -> dict[str, Any]:
    if section not in VALID_SECTIONS:
        raise HTTPException(status_code=400, detail=f"Invalid section '{section}'")
    state = load_brand_state()
    payload = req.model_dump(exclude_none=True)
    new_id = f"{section[:3]}-{uuid.uuid4().hex[:6]}"

    if section == "colors":
        hex_val = str(payload.get("hex", "#0B0C0E")).strip().upper()
        if not hex_val.startswith("#"):
            hex_val = "#" + hex_val
        if not re.match(r"^#[0-9A-F]{6}$", hex_val):
            hex_val = "#0B0C0E"
        item = {
            "id": new_id,
            "name": payload.get("name") or "New Brand Colour",
            "hex": hex_val,
            "role": payload.get("role") or "Accent Token",
            "usage": payload.get("usage") or "Apply purposefully across components.",
            "confidence": float(payload.get("confidence", 1.0)),
            "status": payload.get("status") if payload.get("status") in VALID_STATUSES else "accepted",
        }
    elif section == "typography":
        item = {
            "id": new_id,
            "role": payload.get("role") or "Component Label",
            "family": payload.get("family") or "Inter",
            "fallback": payload.get("fallback") or "system-ui, sans-serif",
            "weight": payload.get("weight") or "500",
            "scale": payload.get("scale") or "1rem / 1.5 line-height",
            "usage": payload.get("usage") or "General interface typography.",
            "status": payload.get("status") if payload.get("status") in VALID_STATUSES else "accepted",
        }
    elif section == "voice":
        item = {
            "id": new_id,
            "pillar": payload.get("pillar") or "Clear & Direct",
            "description": payload.get("description") or "Write with precision and zero filler.",
            "example": payload.get("example") or "Every token is verified before release.",
            "status": payload.get("status") if payload.get("status") in VALID_STATUSES else "accepted",
        }
    else:
        item = {
            "id": new_id,
            "category": payload.get("category") or "General",
            "do": payload.get("do") or "Use approved brand tokens and clear hierarchy.",
            "dont": payload.get("dont") or "Do not introduce unverified styles.",
            "status": payload.get("status") if payload.get("status") in VALID_STATUSES else "accepted",
        }

    state.setdefault(section, []).append(item)
    save_brand_state(state)
    return {"item": item, "brand": state}


@app.delete("/api/brand/{section}/{item_id}")
def delete_section_item(section: str, item_id: str) -> dict[str, Any]:
    state = load_brand_state()
    items, item = _find_section_and_item(state, section, item_id)
    items.remove(item)
    save_brand_state(state)
    return {"deleted": item_id, "brand": state}


@app.post("/api/brand/accept-all")
def accept_all_proposals(req: BulkAcceptRequest | None = None) -> dict[str, Any]:
    state = load_brand_state()
    target_sections = [req.section] if (req and req.section) else list(VALID_SECTIONS)
    for sec in target_sections:
        if sec not in VALID_SECTIONS:
            raise HTTPException(status_code=400, detail=f"Invalid section '{sec}'")
        for item in state.get(sec, []):
            if item.get("status") != "rejected":
                item["status"] = "accepted"
    save_brand_state(state)
    return {"brand": state}


@app.get("/api/brand/export")
def export_brand_context() -> dict[str, Any]:
    state = load_brand_state()
    accepted_colors = [c for c in state.get("colors", []) if c.get("status") == "accepted"] or state.get("colors", [])
    accepted_typo = [t for t in state.get("typography", []) if t.get("status") == "accepted"] or state.get("typography", [])
    accepted_voice = [v for v in state.get("voice", []) if v.get("status") == "accepted"] or state.get("voice", [])
    accepted_rules = [r for r in state.get("rules", []) if r.get("status") == "accepted"] or state.get("rules", [])

    css_lines = [":root {"]
    for idx, c in enumerate(accepted_colors, start=1):
        slug = re.sub(r"[^a-z0-9]+", "-", c["name"].lower()).strip("-") or f"color-{idx}"
        css_lines.append(f"  --brand-{slug}: {c['hex']}; /* {c['role']} */")
    for t in accepted_typo:
        slug = re.sub(r"[^a-z0-9]+", "-", t["role"].lower()).strip("-") or "font"
        css_lines.append(f"  --font-{slug}: '{t['family']}', {t['fallback']};")
    css_lines.append("}")

    md_lines = [
        f"# {state.get('company_name', 'Brand')} — Agent Brand Context (Qontext)",
        f"Source URL: {state.get('url', '')}",
        f"Positioning: {state.get('tagline', '')}",
        f"Design Summary: {state.get('summary', '')}",
        "",
        "## 1. Colour System",
    ]
    for c in accepted_colors:
        md_lines.append(f"- **{c['name']}** (`{c['hex']}`) — *{c['role']}*: {c['usage']}")
    md_lines.append("\n## 2. Typography Hierarchy")
    for t in accepted_typo:
        md_lines.append(
            f"- **{t['role']}**: `{t['family']}` ({t['fallback']}) | Weight `{t['weight']}` | Scale `{t['scale']}` — {t['usage']}"
        )
    md_lines.append("\n## 3. Tone of Voice Pillars")
    for v in accepted_voice:
        md_lines.append(f"- **{v['pillar']}**: {v['description']} *(e.g. \"{v['example']}\")*")
    md_lines.append("\n## 4. Do / Don't Guardrails")
    for r in accepted_rules:
        md_lines.append(f"- **[{r['category']}] DO**: {r['do']} | **DON'T**: {r['dont']}")

    return {
        "company_name": state.get("company_name"),
        "url": state.get("url"),
        "counts": {
            "accepted_colors": len([c for c in state.get("colors", []) if c.get("status") == "accepted"]),
            "accepted_typography": len([t for t in state.get("typography", []) if t.get("status") == "accepted"]),
            "accepted_voice": len([v for v in state.get("voice", []) if v.get("status") == "accepted"]),
            "accepted_rules": len([r for r in state.get("rules", []) if r.get("status") == "accepted"]),
            "total_items": sum(len(state.get(s, [])) for s in VALID_SECTIONS),
        },
        "css_variables": "\n".join(css_lines),
        "agent_markdown": "\n".join(md_lines),
        "mcp_resource": {
            "uri": f"qontext://brand/{state.get('id', 'default')}/system",
            "mimeType": "application/json",
            "system": {
                "company_name": state.get("company_name"),
                "url": state.get("url"),
                "tagline": state.get("tagline"),
                "summary": state.get("summary"),
                "colors": accepted_colors,
                "typography": accepted_typo,
                "voice": accepted_voice,
                "rules": accepted_rules,
            },
        },
    }
