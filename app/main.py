from __future__ import annotations

import copy
import html
import ipaddress
import json
import logging
import math
import os
import re
import socket
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator, model_validator

logger = logging.getLogger("qontext")

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
STATE_DIR = BASE_DIR / "state"
STATIC_DIR = BASE_DIR / "static"

SEED_FILE = DATA_DIR / "seed_brands.json"
STATE_FILE = STATE_DIR / "brand_state.json"

STATE_LOCK = threading.RLock()

MAX_URL_LENGTH = 2048
MAX_NOTES_LENGTH = 2000
MAX_CONTEXT_LENGTH = 1000
MAX_TEXT_LENGTH = 2000
MAX_SVG_BYTES = 50 * 1024

PER_IP_LIMIT_PER_MINUTE = 10
PER_IP_WINDOW_SECONDS = 60.0
DAILY_GEMINI_CAP = 200
DAILY_WINDOW_SECONDS = 86400.0
MAX_ONBOARD_CACHE_ENTRIES = 256

RATE_LIMIT_LOCK = threading.RLock()
_IP_REQUEST_LOG: dict[str, list[float]] = {}
_DAILY_GEMINI_LOG: list[float] = []
_ONBOARD_URL_CACHE: dict[str, dict[str, Any]] = {}


def reset_rate_limits_and_cache() -> None:
    """Clear in-memory rate limits, daily Gemini usage log, and onboarding URL cache."""
    with RATE_LIMIT_LOCK:
        _IP_REQUEST_LOG.clear()
        _DAILY_GEMINI_LOG.clear()
        _ONBOARD_URL_CACHE.clear()


def _get_client_ip(request: Request | None) -> str:
    if request is None:
        return "local"
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        first_ip = forwarded.split(",")[0].strip()
        if first_ip:
            return first_ip
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _enforce_per_ip_rate_limit(client_ip: str) -> None:
    """Enforce per-IP rate limit (~10 requests/minute); raise HTTP 429 on the 11th call."""
    now = time.monotonic()
    cutoff = now - PER_IP_WINDOW_SECONDS
    with RATE_LIMIT_LOCK:
        timestamps = _IP_REQUEST_LOG.get(client_ip, [])
        timestamps = [ts for ts in timestamps if ts > cutoff]
        if len(timestamps) >= PER_IP_LIMIT_PER_MINUTE:
            _IP_REQUEST_LOG[client_ip] = timestamps
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded ({PER_IP_LIMIT_PER_MINUTE} requests per minute). Please retry shortly.",
            )
        timestamps.append(now)
        _IP_REQUEST_LOG[client_ip] = timestamps


def _try_consume_daily_gemini_quota() -> bool:
    """Return True and record a Gemini call if under DAILY_GEMINI_CAP; False when daily cap is reached."""
    now = time.monotonic()
    cutoff = now - DAILY_WINDOW_SECONDS
    with RATE_LIMIT_LOCK:
        valid = [ts for ts in _DAILY_GEMINI_LOG if ts > cutoff]
        _DAILY_GEMINI_LOG[:] = valid
        if len(_DAILY_GEMINI_LOG) >= DAILY_GEMINI_CAP:
            return False
        _DAILY_GEMINI_LOG.append(now)
        return True


def _canonical_cache_url(normalized_url: str) -> str:
    parsed = urlparse(normalized_url)
    scheme = (parsed.scheme or "https").lower()
    host = (parsed.hostname or "").lower()
    port = f":{parsed.port}" if parsed.port and not (
        (scheme == "http" and parsed.port == 80) or (scheme == "https" and parsed.port == 443)
    ) else ""
    path = parsed.path.rstrip("/") or ""
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{scheme}://{host}{port}{path}{query}"


app = FastAPI(
    title="Qontext — Brand as Software",
    description="Agent-driven brand home, onboarding, and living design system platform",
    version="0.4.0",
)

STATIC_DIR.mkdir(parents=True, exist_ok=True)
STATE_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

VALID_SECTIONS = {"logos", "colors", "typography", "voice", "examples", "rules"}
VALID_STATUSES = {"proposed", "accepted", "rejected"}


class OnboardRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=MAX_URL_LENGTH, description="Company website URL to inspect")
    notes: str | None = Field(default=None, max_length=MAX_NOTES_LENGTH, description="Optional design notes or context")
    fetch_live: bool = Field(default=True, description="Whether to attempt fetching the live website HTML")
    answers: dict[str, str] | None = Field(default=None, description="Optional answers to follow-up onboarding questions")

    @field_validator("answers")
    @classmethod
    def _validate_answers(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        if v is not None:
            for k, val in v.items():
                if len(str(k)) > MAX_NOTES_LENGTH or len(str(val)) > MAX_NOTES_LENGTH:
                    raise ValueError(f"Answer fields cannot exceed {MAX_NOTES_LENGTH} characters")
        return v


class FollowUpAnswerRequest(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict, description="Follow-up answers keyed by question ID or text")
    url: str | None = Field(default=None, max_length=MAX_URL_LENGTH, description="Optional URL to re-stage proposals with follow-up answers")

    @field_validator("answers")
    @classmethod
    def _validate_answers(cls, v: dict[str, str]) -> dict[str, str]:
        for k, val in v.items():
            if len(str(k)) > MAX_NOTES_LENGTH or len(str(val)) > MAX_NOTES_LENGTH:
                raise ValueError(f"Answer fields cannot exceed {MAX_NOTES_LENGTH} characters")
        return v


class BrandMetaUpdate(BaseModel):
    company_name: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    url: str | None = Field(default=None, max_length=MAX_URL_LENGTH)
    tagline: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    summary: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)

    @field_validator("company_name")
    @classmethod
    def _validate_company_name(cls, v: str | None) -> str | None:
        if v is not None:
            stripped = v.strip()
            if not stripped:
                raise ValueError("company_name cannot be blank")
            return stripped
        return v


class ItemUpdateRequest(BaseModel):
    # Logos
    name: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    variant: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    svg: str | None = None
    background: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    clearspace: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    # Colors
    hex: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    role: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    usage: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    # Typography
    family: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    fallback: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    weight: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    scale: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    # Voice
    pillar: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    description: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    example: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    # Examples
    title: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    category: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    snippet: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    # Rules
    do: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    dont: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    # Shared across all items
    agent_guidance: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    status: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str | None) -> str | None:
        if v is not None:
            stripped = v.strip()
            if not stripped:
                raise ValueError("name cannot be blank")
            return stripped
        return v

    @field_validator("svg")
    @classmethod
    def _validate_svg_size(cls, v: str | None) -> str | None:
        if v is not None:
            if len(v.encode("utf-8")) > MAX_SVG_BYTES:
                raise ValueError(f"SVG exceeds maximum size of {MAX_SVG_BYTES} bytes (50KB)")
        return v

    @field_validator("confidence")
    @classmethod
    def _validate_confidence(cls, v: float | None) -> float | None:
        if v is not None:
            if math.isnan(v) or math.isinf(v) or v < 0.0 or v > 1.0:
                raise ValueError("confidence must be between 0 and 1")
        return v


class BulkAcceptRequest(BaseModel):
    section: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH, description="Optional section to accept; if omitted, accepts all")


class GuidanceEnhanceRequest(BaseModel):
    section: str = Field(..., max_length=MAX_TEXT_LENGTH, description="Brand section name (logos, colors, typography, voice, examples, rules)")
    item_id: str = Field(..., max_length=MAX_TEXT_LENGTH, description="ID of the item in that section")
    context: str | None = Field(default=None, max_length=MAX_CONTEXT_LENGTH, description="Optional extra instruction for sharpening agent guidance")


def _load_seed_presets() -> list[dict[str, Any]]:
    if not SEED_FILE.exists():
        return []
    with SEED_FILE.open("r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get("presets", [])


DANGEROUS_SVG_TAGS = (
    "script",
    "foreignobject",
    "iframe",
    "object",
    "embed",
    "applet",
    "meta",
    "link",
)


def sanitize_svg(raw_svg: str, fallback_svg: str | None = None) -> str:
    """
    Sanitize an SVG payload before saving to prevent stored XSS.
    Strips <script>, <foreignObject> (and other active embedding tags),
    all on* event handler attributes, and javascript:/data:/external href/src/xlink:href attributes.
    """
    cleaned = (raw_svg or "").strip()
    if not cleaned:
        return fallback_svg or _generate_brand_monogram_svg("Q", "#0B0C0E", "#F7F5F0", "#FF4F1F")

    svg_match = re.search(r"<svg\b[^>]*>.*?</svg>", cleaned, flags=re.IGNORECASE | re.DOTALL)
    if not svg_match:
        svg_self = re.search(r"<svg\b[^>]*/>", cleaned, flags=re.IGNORECASE | re.DOTALL)
        if svg_self:
            cleaned = svg_self.group(0)
        elif not cleaned.lower().startswith("<svg"):
            return fallback_svg or _generate_brand_monogram_svg("Q", "#0B0C0E", "#F7F5F0", "#FF4F1F")
    else:
        cleaned = svg_match.group(0)

    # 1. Strip dangerous paired and self-closing/unclosed tags (<script>, <foreignObject>, etc.)
    for tag in DANGEROUS_SVG_TAGS:
        cleaned = re.sub(
            rf"<\s*{tag}\b[^>]*>.*?<\s*/\s*{tag}\s*>",
            "",
            cleaned,
            flags=re.IGNORECASE | re.DOTALL,
        )
        cleaned = re.sub(
            rf"<\s*/?\s*{tag}\b[^>]*/?>",
            "",
            cleaned,
            flags=re.IGNORECASE | re.DOTALL,
        )

    # 2. Strip all on* event attributes (quoted or unquoted)
    cleaned = re.sub(
        r"""\s+on[a-zA-Z0-9_-]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+)""",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )

    # 3. Strip unsafe or external href / xlink:href / src / action / formaction attributes (allow only local #fragment refs)
    def _clean_href_attr(match: re.Match[str]) -> str:
        raw_val = match.group("val")
        if (raw_val.startswith('"') and raw_val.endswith('"')) or (
            raw_val.startswith("'") and raw_val.endswith("'")
        ):
            val = raw_val[1:-1]
        else:
            val = raw_val
        unescaped = html.unescape(val).strip()
        normalized = re.sub(r"[\s\x00-\x1f]+", "", unescaped).lower()
        if normalized.startswith("#") and not any(
            bad in normalized for bad in ("javascript:", "data:", "vbscript:", "http:", "https:", "//")
        ):
            return match.group(0)
        return ""

    cleaned = re.sub(
        r"""\s+(?:(?:xlink:)?href|src|action|formaction)\s*=\s*(?P<val>"[^"]*"|'[^']*'|[^\s"'=<>`]+)""",
        _clean_href_attr,
        cleaned,
        flags=re.IGNORECASE,
    )

    # 4. Strip url(...) references inside attributes/styles that point to javascript:, data:, or external URLs
    def _clean_css_url(match: re.Match[str]) -> str:
        inner = html.unescape(match.group(1)).strip().strip("\"'").strip()
        norm_inner = re.sub(r"[\s\x00-\x1f]+", "", inner).lower()
        if norm_inner.startswith("#"):
            return match.group(0)
        return "none"

    cleaned = re.sub(
        r"url\(\s*([^)]*?)\s*\)",
        _clean_css_url,
        cleaned,
        flags=re.IGNORECASE,
    )

    # Ensure xmlns is present for standalone <img src="data:image/svg+xml,..."> rendering
    if "xmlns=" not in cleaned.lower():
        cleaned = re.sub(
            r"^<svg\b",
            '<svg xmlns="http://www.w3.org/2000/svg"',
            cleaned,
            count=1,
            flags=re.IGNORECASE,
        )

    return cleaned


def _ensure_brand_sections(state: dict[str, Any]) -> dict[str, Any]:
    """Ensure all required brand home sections and agent_guidance fields exist on state."""
    presets = _load_seed_presets()
    default_preset = presets[0] if presets else {}

    company_name = state.get("company_name", "Brand")
    for sec in VALID_SECTIONS:
        if sec not in state or not isinstance(state[sec], list):
            state[sec] = copy.deepcopy(default_preset.get(sec, []))
        for item in state[sec]:
            if sec == "logos":
                fallback_svg = _generate_brand_monogram_svg(company_name, "#0B0C0E", "#F7F5F0", "#FF4F1F")
                item["svg"] = sanitize_svg(str(item.get("svg") or ""), fallback_svg=fallback_svg)
            if not item.get("agent_guidance"):
                item["agent_guidance"] = _synthesize_default_guidance(sec, item, company_name)
            if item.get("status") not in VALID_STATUSES:
                item["status"] = "accepted"
    if "follow_up_questions" not in state or not isinstance(state["follow_up_questions"], list):
        state["follow_up_questions"] = []
    if "signal_strength" not in state:
        state["signal_strength"] = "strong"
    return state


def _synthesize_default_guidance(section: str, item: dict[str, Any], company_name: str = "Brand") -> str:
    if section == "logos":
        variant = item.get("variant") or "Primary Mark"
        clearspace = item.get("clearspace") or "16px minimum clearspace"
        bg = item.get("background") or "#F7F5F0"
        return (
            f"Render the {variant} vector cleanly on {bg} surfaces with {clearspace}. "
            "Never distort aspect ratio, recolor internal paths, or place over low-contrast imagery."
        )
    if section == "colors":
        name = item.get("name") or "Brand Token"
        hex_val = item.get("hex") or "#0B0C0E"
        role = item.get("role") or "Surface / Accent"
        return (
            f"Bind {name} ({hex_val}) to '{role}' tokens. "
            f"{item.get('usage', 'Maintain strict WCAG AA contrast against paired foregrounds.')}"
        )
    if section == "typography":
        family = item.get("family") or "Inter"
        role = item.get("role") or "UI Copy"
        scale = item.get("scale") or "1rem / 1.5"
        return (
            f"Enforce '{family}' for {role} at scale ({scale}). "
            "Never substitute unapproved system fonts or alter tracking rules."
        )
    if section == "voice":
        pillar = item.get("pillar") or "Direct Clarity"
        return (
            f"Apply '{pillar}' across generated copy: {item.get('description', 'write with concrete precision')}. "
            f"Benchmark tone against: \"{item.get('example', '')}\""
        )
    if section == "examples":
        title = item.get("title") or "Exemplar Pattern"
        category = item.get("category") or "UI Pattern"
        return (
            f"Use '{title}' ({category}) as the structural reference for layout, token pairing, and voice cadence."
        )
    if section == "rules":
        cat = item.get("category") or "Guardrail"
        return (
            f"Enforce [{cat}] before emitting output: verify '{item.get('do', '')}' and reject patterns matching '{item.get('dont', '')}'."
        )
    return f"Follow {company_name} brand system conventions strictly."


def _default_brand_state() -> dict[str, Any]:
    presets = _load_seed_presets()
    if presets:
        initial = copy.deepcopy(presets[0])
        initial["onboarding_source"] = "seed"
        initial["agent_steps"] = [
            "Loaded Qontext reference brand home (logos, colours, typography, voice, examples, guardrails)",
            "Ready for direct editing, preset switching, or URL onboarding",
        ]
        initial["follow_up_questions"] = []
        initial["signal_strength"] = "strong"
        return _ensure_brand_sections(initial)
    return {
        "id": "default",
        "url": "https://qontext.ai",
        "company_name": "Qontext",
        "tagline": "Brand as Software",
        "summary": "Living brand and design system for humans and AI agents.",
        "onboarding_source": "seed",
        "agent_steps": [],
        "follow_up_questions": [],
        "signal_strength": "strong",
        "logos": [],
        "colors": [],
        "typography": [],
        "voice": [],
        "examples": [],
        "rules": [],
    }


def load_brand_state() -> dict[str, Any]:
    with STATE_LOCK:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        if STATE_FILE.exists():
            try:
                with STATE_FILE.open("r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception as exc:
                logger.error("Failed to parse brand state file %s: %s", STATE_FILE, exc, exc_info=True)
                raise HTTPException(
                    status_code=500,
                    detail="Corrupted brand state file; refusing to overwrite existing state",
                ) from exc
            if not isinstance(data, dict):
                logger.error("Brand state file %s did not contain a JSON object", STATE_FILE)
                raise HTTPException(
                    status_code=500,
                    detail="Corrupted brand state file; expected JSON object",
                )
            return _ensure_brand_sections(data)
        state = _default_brand_state()
        save_brand_state(state)
        return state


def save_brand_state(state: dict[str, Any]) -> dict[str, Any]:
    with STATE_LOCK:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        _ensure_brand_sections(state)
        serialized = json.dumps(state, indent=2)
        fd, tmp_path = tempfile.mkstemp(
            dir=str(STATE_DIR),
            prefix=f".{STATE_FILE.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                tmp_file.write(serialized)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, STATE_FILE)
        except Exception:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            raise
        return state


BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata.google.internal",
    "metadata",
}


def _validate_ip_address(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address, label: str = "Host") -> None:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
        _validate_ip_address(ip_obj.ipv4_mapped, label)
    if (
        ip_obj.is_loopback
        or ip_obj.is_private
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
    ):
        raise ValueError(
            f"{label} resolves to a restricted internal, loopback, link-local, or reserved IP address ({ip_obj})"
        )


def _validate_public_hostname(hostname: str, resolve_dns: bool = False) -> None:
    host = hostname.strip().lower().rstrip(".")
    if not host:
        raise ValueError("Please enter a valid website URL (e.g. https://stripe.com)")

    if (
        host in BLOCKED_HOSTNAMES
        or host.endswith(".localhost")
        or host.endswith(".local")
        or host.endswith(".internal")
    ):
        raise ValueError("Internal or loopback hosts (such as localhost) are not allowed")

    # Direct IP literal check (including bracketed IPv6 stripped by urlparse.hostname)
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        _validate_ip_address(ip_obj, f"Host '{hostname}'")
        return

    # Catch numeric / shorthand IPv4 notations (e.g. 127.1, 0x7f000001, octal)
    try:
        packed = socket.inet_aton(host)
        ip_v4 = ipaddress.IPv4Address(packed)
        _validate_ip_address(ip_v4, f"Host '{hostname}'")
        return
    except OSError:
        pass

    if "." not in host:
        raise ValueError("Please enter a valid public website URL (e.g. https://stripe.com)")

    if resolve_dns:
        try:
            addr_infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
        except socket.gaierror as exc:
            raise ValueError(f"Could not resolve hostname '{hostname}'") from exc
        if not addr_infos:
            raise ValueError(f"Could not resolve hostname '{hostname}'")
        for info in addr_infos:
            sockaddr = info[4]
            if not sockaddr:
                continue
            resolved_ip_str = str(sockaddr[0]).split("%")[0]
            try:
                resolved_ip = ipaddress.ip_address(resolved_ip_str)
            except ValueError as exc:
                raise ValueError(f"Invalid IP resolved for '{hostname}'") from exc
            _validate_ip_address(resolved_ip, f"Host '{hostname}'")


def normalize_url(raw_url: str, resolve_dns: bool = False) -> str:
    cleaned = raw_url.strip()
    if not cleaned:
        raise ValueError("URL cannot be empty")
    scheme_match = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*):", cleaned)
    if scheme_match:
        scheme = scheme_match.group(1).lower()
        if scheme not in {"http", "https"}:
            raise ValueError("Only http:// and https:// URLs are allowed")
        if not re.match(r"^https?://", cleaned, re.IGNORECASE):
            raise ValueError("Please enter a valid http(s) URL (e.g. https://stripe.com)")
    else:
        cleaned = "https://" + cleaned

    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError("Only http:// and https:// URLs are allowed")
    if parsed.username or parsed.password:
        raise ValueError("URLs with embedded credentials are not allowed")
    if not parsed.netloc or not parsed.hostname:
        raise ValueError("Please enter a valid website URL (e.g. https://stripe.com)")

    _validate_public_hostname(parsed.hostname, resolve_dns=resolve_dns)
    return cleaned


def evaluate_signal_strength(signals: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Assess HTML signal richness and generate 2-3 proactive follow-up questions when signals are weak."""
    fetched = bool(signals.get("fetched"))
    hex_colors = signals.get("detected_hex_colors") or []
    fonts = signals.get("detected_fonts") or []
    headings = signals.get("sample_headings") or []
    description = (signals.get("description") or "").strip()

    score = 0
    if fetched:
        score += 1
    if len(hex_colors) >= 2:
        score += 1
    if len(fonts) >= 1:
        score += 1
    if description or len(headings) >= 1:
        score += 1

    is_weak = score < 3
    strength = "weak" if is_weak else "strong"

    if not is_weak:
        return strength, []

    questions: list[dict[str, Any]] = []
    if len(hex_colors) < 2:
        questions.append(
            {
                "id": "palette_direction",
                "topic": "Colour & Surface Polarity",
                "question": "We detected limited colour tokens on the page. Should your primary surface polarity be high-contrast light editorial, deep dark mode, or warm architectural neutral—and what is your signature accent hex?",
                "placeholder": "e.g. Warm alabaster (#F7F5F0) canvas with #FF4F1F signal accent",
            }
        )
    if len(fonts) < 1:
        questions.append(
            {
                "id": "typography_character",
                "topic": "Typographic Hierarchy",
                "question": "Which display and body font pairing best reflects your brand character (e.g. Editorial Serif + Geometric Sans, or Neo-Grotesque + Technical Monospace)?",
                "placeholder": "e.g. Instrument Serif for headlines, Inter for UI, JetBrains Mono for specs",
            }
        )
    if not description and len(headings) < 1:
        questions.append(
            {
                "id": "voice_posture",
                "topic": "Tone of Voice & Audience",
                "question": "Who is your primary audience and what verbal posture should agents adopt (e.g. practitioner-first technical precision, calm executive authority, or bold consumer warmth)?",
                "placeholder": "e.g. Practitioner-first engineering rigor with zero hype adjectives",
            }
        )

    # Guarantee 2-3 follow-up questions whenever signals are weak
    fallback_pool = [
        {
            "id": "voice_posture",
            "topic": "Tone of Voice & Audience",
            "question": "What verbal cadence and guardrails should copywriting agents enforce (e.g. sentence-case headers, zero exclamation marks, concrete metrics over buzzwords)?",
            "placeholder": "e.g. Declarative sentences under 20 words; never use 'revolutionary' or 'magic'",
        },
        {
            "id": "exemplar_focus",
            "topic": "Canonical Brand Artifacts",
            "question": "What is the single most important artifact agents will build for you first (e.g. developer documentation, landing page mastheads, or product changelog notes)?",
            "placeholder": "e.g. High-contrast landing page heroes and technical release notes",
        },
        {
            "id": "palette_direction",
            "topic": "Colour & Contrast Discipline",
            "question": "What accent budget and contrast rules should agents follow when applying your brand palette?",
            "placeholder": "e.g. Anchor 85% in neutral surfaces; reserve accent colour for <10% focal CTAs",
        },
    ]
    existing_ids = {q["id"] for q in questions}
    for fb in fallback_pool:
        if len(questions) >= 3:
            break
        if fb["id"] not in existing_ids:
            questions.append(fb)
            existing_ids.add(fb["id"])

    return strength, questions[:3]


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


MAX_REDIRECT_HOPS = 5


def fetch_website_signals(url: str, allow_network: bool = True) -> dict[str, Any]:
    if not allow_network:
        return {"url": url, "fetched": False}

    current_url = normalize_url(url, resolve_dns=True)
    headers = {
        "User-Agent": "QontextBrandAgent/1.0 (+https://qontext.ai)",
        "Accept": "text/html,application/xhtml+xml",
    }
    try:
        with httpx.Client(timeout=4.0, follow_redirects=False) as client:
            for _ in range(MAX_REDIRECT_HOPS + 1):
                resp = client.get(current_url, headers=headers)
                if resp.status_code in {301, 302, 303, 307, 308}:
                    location = (resp.headers.get("location") or "").strip() if hasattr(resp, "headers") and resp.headers else ""
                    if not location:
                        return {"url": url, "fetched": False}
                    next_url = urljoin(current_url, location)
                    current_url = normalize_url(next_url, resolve_dns=True)
                    continue
                if resp.status_code < 400 and getattr(resp, "text", ""):
                    signals = extract_signals_from_html(resp.text[:80000], current_url)
                    signals["fetched"] = True
                    return signals
                break
            else:
                raise ValueError(f"Too many redirects (exceeded {MAX_REDIRECT_HOPS} hops)")
    except ValueError:
        raise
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


def _generate_brand_monogram_svg(letter: str, bg_hex: str, fg_hex: str, accent_hex: str) -> str:
    safe_letter = html.escape((letter or "Q")[0].upper())
    return (
        f'<svg viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        f'<rect x="6" y="6" width="52" height="52" rx="14" fill="{bg_hex}"/>'
        f'<text x="30" y="42" text-anchor="middle" fill="{fg_hex}" font-family="system-ui, sans-serif" font-weight="700" font-size="28">{safe_letter}</text>'
        f'<circle cx="46" cy="18" r="5" fill="{accent_hex}"/>'
        f"</svg>"
    )


def _normalize_proposal_payload(payload: dict[str, Any], url: str, source: str, steps: list[str]) -> dict[str, Any]:
    parsed = urlparse(url)
    host = (parsed.hostname or "brand.com").replace("www.", "")
    default_company = host.split(".")[0].replace("-", " ").title()
    company_name = str(payload.get("company_name") or default_company)

    colors = []
    for idx, c in enumerate(payload.get("colors", [])[:6], start=1):
        hex_val = str(c.get("hex", "#0B0C0E")).strip().upper()
        if not re.match(r"^#[0-9A-F]{6}$", hex_val):
            hex_val = "#0B0C0E"
        item = {
            "id": str(c.get("id") or f"col-{uuid.uuid4().hex[:6]}-{idx}"),
            "name": str(c.get("name") or f"Brand Swatch {idx}"),
            "hex": hex_val,
            "role": str(c.get("role") or "Brand Token"),
            "usage": str(c.get("usage") or "Apply consistently across surfaces and components."),
            "agent_guidance": str(c.get("agent_guidance") or ""),
            "confidence": float(c.get("confidence", 0.92)),
            "status": "proposed",
        }
        if not item["agent_guidance"]:
            item["agent_guidance"] = _synthesize_default_guidance("colors", item, company_name)
        colors.append(item)

    if not colors:
        default_colors = [
            ("Obsidian Ink", "#0B0C0E", "Primary Ink & Dark Surface", "Headlines, primary navigation, and dark containers."),
            ("Warm Alabaster", "#F7F5F0", "Primary Canvas Background", "Default light canvas and editorial breathing room."),
            ("Signal Accent", "#FF4F1F", "Brand Accent & Primary CTA", "Primary interactive buttons and active indicators (<10% viewport)."),
            ("Graphite Slate", "#5C6068", "Secondary Copy & Hairlines", "Supporting metadata, captions, and 1px structural dividers."),
        ]
        for idx, (c_name, c_hex, c_role, c_usage) in enumerate(default_colors, start=1):
            item = {
                "id": f"col-{uuid.uuid4().hex[:6]}-{idx}",
                "name": f"{company_name} {c_name}",
                "hex": c_hex,
                "role": c_role,
                "usage": c_usage,
                "agent_guidance": "",
                "confidence": 0.92,
                "status": "proposed",
            }
            item["agent_guidance"] = _synthesize_default_guidance("colors", item, company_name)
            colors.append(item)

    primary_dark = colors[0]["hex"] if colors else "#0B0C0E"
    primary_light = colors[1]["hex"] if len(colors) > 1 else "#F7F5F0"
    primary_accent = colors[2]["hex"] if len(colors) > 2 else "#FF4F1F"

    raw_logos = payload.get("logos", [])
    logos = []
    if raw_logos:
        for idx, lg in enumerate(raw_logos[:4], start=1):
            bg_val = str(lg.get("background") or primary_light).strip()
            fallback_svg = _generate_brand_monogram_svg(company_name, primary_dark, primary_light, primary_accent)
            svg_val = sanitize_svg(str(lg.get("svg") or "").strip(), fallback_svg=fallback_svg)
            item = {
                "id": str(lg.get("id") or f"log-{uuid.uuid4().hex[:6]}-{idx}"),
                "name": str(lg.get("name") or f"{company_name} Primary Mark"),
                "variant": str(lg.get("variant") or "Primary Lockup"),
                "svg": svg_val,
                "background": bg_val,
                "clearspace": str(lg.get("clearspace") or "Minimum 16px clearspace on all sides."),
                "usage": str(lg.get("usage") or f"Primary brand attribution across {company_name} properties."),
                "agent_guidance": str(lg.get("agent_guidance") or ""),
                "status": "proposed",
            }
            if not item["agent_guidance"]:
                item["agent_guidance"] = _synthesize_default_guidance("logos", item, company_name)
            logos.append(item)
    else:
        logos = [
            {
                "id": f"log-{uuid.uuid4().hex[:6]}-1",
                "name": f"{company_name} Primary Monogram",
                "variant": "Primary Mark (Dark on Light)",
                "svg": _generate_brand_monogram_svg(company_name, primary_dark, primary_light, primary_accent),
                "background": primary_light,
                "clearspace": "16px minimum clearspace (0.5x glyph width); minimum 24px render size.",
                "usage": f"Primary navigation header and light-mode surfaces for {company_name}.",
                "agent_guidance": f"Render on {primary_light} backgrounds with 16px minimum clearspace. Never alter aspect ratio or recolor the {primary_accent} signal dot.",
                "status": "proposed",
            },
            {
                "id": f"log-{uuid.uuid4().hex[:6]}-2",
                "name": f"{company_name} Inverted Crest",
                "variant": "Inverted Mark (Light on Dark)",
                "svg": _generate_brand_monogram_svg(company_name, primary_light, primary_dark, primary_accent),
                "background": primary_dark,
                "clearspace": "16px clearspace on dark containers; pair with monospace badge in developer views.",
                "usage": f"Dark hero banners, terminal cards, and footer attribution for {company_name}.",
                "agent_guidance": f"Use exclusively on dark containers ({primary_dark}). Never place on mid-tone grey backgrounds.",
                "status": "proposed",
            },
        ]

    typography = []
    for idx, t in enumerate(payload.get("typography", [])[:4], start=1):
        item = {
            "id": str(t.get("id") or f"typ-{uuid.uuid4().hex[:6]}-{idx}"),
            "role": str(t.get("role") or "Display & Headlines"),
            "family": str(t.get("family") or "Inter"),
            "fallback": str(t.get("fallback") or "system-ui, sans-serif"),
            "weight": str(t.get("weight") or "500 / 600"),
            "scale": str(t.get("scale") or "2.5rem / 1.15 line-height / -0.02em tracking"),
            "usage": str(t.get("usage") or "Use for structural headings and primary UI labels."),
            "agent_guidance": str(t.get("agent_guidance") or ""),
            "status": "proposed",
        }
        if not item["agent_guidance"]:
            item["agent_guidance"] = _synthesize_default_guidance("typography", item, company_name)
        typography.append(item)

    if not typography:
        default_typo = [
            ("Display & Headlines", "Plus Jakarta Sans", "system-ui, sans-serif", "600 / 700", "2.75rem / 1.12 line-height / -0.025em tracking", f"Hero statements and primary section headings for {company_name}."),
            ("UI & Body Copy", "Inter", "system-ui, sans-serif", "400 / 500", "1.0rem / 1.6 line-height / -0.01em tracking", "Core interface controls, paragraphs, and documentation."),
            ("Technical Specs & Tokens", "JetBrains Mono", "monospace", "500", "0.8125rem / 1.45 line-height / 0em tracking", "Code blocks, token identifiers, and tabular metrics."),
        ]
        for idx, (t_role, t_fam, t_fb, t_wt, t_sc, t_use) in enumerate(default_typo, start=1):
            item = {
                "id": f"typ-{uuid.uuid4().hex[:6]}-{idx}",
                "role": t_role,
                "family": t_fam,
                "fallback": t_fb,
                "weight": t_wt,
                "scale": t_sc,
                "usage": t_use,
                "agent_guidance": "",
                "status": "proposed",
            }
            item["agent_guidance"] = _synthesize_default_guidance("typography", item, company_name)
            typography.append(item)

    voice = []
    for idx, v in enumerate(payload.get("voice", [])[:4], start=1):
        item = {
            "id": str(v.get("id") or f"voi-{uuid.uuid4().hex[:6]}-{idx}"),
            "pillar": str(v.get("pillar") or "Direct Clarity"),
            "description": str(v.get("description") or "Lead with concrete outcomes and crisp terminology."),
            "example": str(v.get("example") or "Built for teams that care about precision at scale."),
            "agent_guidance": str(v.get("agent_guidance") or ""),
            "status": "proposed",
        }
        if not item["agent_guidance"]:
            item["agent_guidance"] = _synthesize_default_guidance("voice", item, company_name)
        voice.append(item)

    if not voice:
        default_voice = [
            ("Concrete & Practitioner-First", f"Speak directly to builders using {company_name}'s domain vocabulary without fluff.", f"{company_name} turns complex workflows into deterministic outcomes."),
            ("Confident Restraint", "Let product evidence and clear metrics carry the narrative instead of hype adjectives.", "Ship on-brand interfaces backed by verifiable design tokens."),
        ]
        for idx, (v_pil, v_desc, v_ex) in enumerate(default_voice, start=1):
            item = {
                "id": f"voi-{uuid.uuid4().hex[:6]}-{idx}",
                "pillar": v_pil,
                "description": v_desc,
                "example": v_ex,
                "agent_guidance": "",
                "status": "proposed",
            }
            item["agent_guidance"] = _synthesize_default_guidance("voice", item, company_name)
            voice.append(item)

    raw_examples = payload.get("examples", [])
    examples = []
    if raw_examples:
        for idx, ex in enumerate(raw_examples[:4], start=1):
            item = {
                "id": str(ex.get("id") or f"ex-{uuid.uuid4().hex[:6]}-{idx}"),
                "title": str(ex.get("title") or f"{company_name} Exemplar {idx}"),
                "category": str(ex.get("category") or "UI & Copy Pattern"),
                "description": str(ex.get("description") or f"Canonical reference implementation for {company_name}."),
                "snippet": str(ex.get("snippet") or f"{company_name} — Precision built for modern teams."),
                "agent_guidance": str(ex.get("agent_guidance") or ""),
                "status": "proposed",
            }
            if not item["agent_guidance"]:
                item["agent_guidance"] = _synthesize_default_guidance("examples", item, company_name)
            examples.append(item)
    else:
        head_font = typography[0]["family"] if typography else "Inter"
        examples = [
            {
                "id": f"ex-{uuid.uuid4().hex[:6]}-1",
                "title": f"{company_name} Hero Masthead Component",
                "category": "Landing Page UI",
                "description": f"Canonical hero layout pairing {head_font} display type with {primary_light} canvas and {primary_accent} focal CTA.",
                "snippet": (
                    f'<section style="background:{primary_light};color:{primary_dark};padding:2.5rem;border:1px solid rgba(0,0,0,0.12)">\n'
                    f'  <span style="color:{primary_accent};font-family:monospace;font-size:0.75rem;letter-spacing:0.08em">SYSTEM // {company_name.upper()}</span>\n'
                    f'  <h1 style="font-family:\'{head_font}\',sans-serif;font-size:2.5rem;margin-top:0.5rem">{payload.get("tagline") or company_name}</h1>\n'
                    f"</section>"
                ),
                "agent_guidance": f"Replicate this 3-tier hierarchy (monospace eyebrow in {primary_accent}, sentence-case {head_font} H1, restrained subcopy) for all top-of-page headers.",
                "status": "proposed",
            },
            {
                "id": f"ex-{uuid.uuid4().hex[:6]}-2",
                "title": f"{company_name} Release Announcement Copy",
                "category": "Editorial Copy",
                "description": "Short, high-signal product copy demonstrating concrete mechanisms over generic hype.",
                "snippet": (
                    f"{company_name} ships deterministic workflows for your team.\n\n"
                    f"{voice[0]['example'] if voice else 'Every token and component is verified before release.'}"
                ),
                "agent_guidance": "Open with a declarative statement under 12 words. State the concrete user outcome in the second sentence without exclamation marks.",
                "status": "proposed",
            },
        ]

    rules = []
    for idx, r in enumerate(payload.get("rules", [])[:6], start=1):
        item = {
            "id": str(r.get("id") or f"rul-{uuid.uuid4().hex[:6]}-{idx}"),
            "category": str(r.get("category") or "Brand Guardrail"),
            "do": str(r.get("do") or "Follow defined token hierarchy and concise sentence-case copy."),
            "dont": str(r.get("dont") or "Never invent off-palette accents or use generic filler phrases."),
            "agent_guidance": str(r.get("agent_guidance") or ""),
            "status": "proposed",
        }
        if not item["agent_guidance"]:
            item["agent_guidance"] = _synthesize_default_guidance("rules", item, company_name)
        rules.append(item)

    if not rules:
        default_rules = [
            ("Colour Discipline", f"Anchor 85% of layouts in {primary_light} and {primary_dark}, reserving {primary_accent} for focal actions.", f"Never combine {primary_accent} with competing neon gradients or low-contrast text."),
            ("Typographic Hierarchy", f"Set {typography[0]['family']} headlines in sentence case with tight tracking.", "Never set full sentences in ALL CAPS or center-align long body paragraphs."),
            ("Tone of Voice", "State capabilities with specific mechanisms and measurable user outcomes.", "Avoid generic AI clichés ('supercharge', 'unleash', 'magic') or exclamation points."),
        ]
        for idx, (r_cat, r_do, r_dont) in enumerate(default_rules, start=1):
            item = {
                "id": f"rul-{uuid.uuid4().hex[:6]}-{idx}",
                "category": r_cat,
                "do": r_do,
                "dont": r_dont,
                "agent_guidance": "",
                "status": "proposed",
            }
            item["agent_guidance"] = _synthesize_default_guidance("rules", item, company_name)
            rules.append(item)

    raw_questions = payload.get("follow_up_questions")
    follow_up_questions: list[dict[str, Any]] = []
    if isinstance(raw_questions, list):
        for idx, q in enumerate(raw_questions[:3], start=1):
            if isinstance(q, dict) and q.get("question"):
                follow_up_questions.append(
                    {
                        "id": str(q.get("id") or f"q-{idx}"),
                        "topic": str(q.get("topic") or "Brand Refinement"),
                        "question": str(q.get("question")),
                        "placeholder": str(q.get("placeholder") or "Share your preference..."),
                    }
                )
            elif isinstance(q, str) and q.strip():
                follow_up_questions.append(
                    {
                        "id": f"q-{idx}",
                        "topic": "Brand Refinement",
                        "question": q.strip(),
                        "placeholder": "Share your preference...",
                    }
                )

    return {
        "id": str(payload.get("id") or host.replace(".", "-")),
        "url": url,
        "company_name": company_name,
        "tagline": str(
            payload.get("tagline")
            or f"Codified brand and design system extracted from {host}."
        ),
        "summary": str(
            payload.get("summary")
            or f"Agent-synthesized visual identity, typographic hierarchy, tone of voice, exemplary work, and guardrails for {host}."
        ),
        "onboarding_source": source,
        "agent_steps": steps,
        "follow_up_questions": follow_up_questions,
        "logos": logos,
        "colors": colors,
        "typography": typography,
        "voice": voice,
        "examples": examples,
        "rules": rules,
    }


def _item_dedup_key(section: str, item: dict[str, Any]) -> str:
    if section == "logos":
        return f"{str(item.get('name', '')).strip().lower()}|{str(item.get('variant', '')).strip().lower()}"
    if section == "colors":
        return f"{str(item.get('hex', '')).strip().upper()}|{str(item.get('name', '')).strip().lower()}"
    if section == "typography":
        return f"{str(item.get('role', '')).strip().lower()}|{str(item.get('family', '')).strip().lower()}"
    if section == "voice":
        return str(item.get("pillar", "")).strip().lower()
    if section == "examples":
        return str(item.get("title", "")).strip().lower()
    if section == "rules":
        return f"{str(item.get('category', '')).strip().lower()}|{str(item.get('do', '')).strip().lower()[:50]}"
    return str(item.get("id", ""))


def merge_onboarding_proposal(
    current_state: dict[str, Any],
    proposal: dict[str, Any],
    signal_strength: str,
    follow_up_questions: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, int]]:
    """
    Stage onboarding proposals for review without overwriting accepted brand items.
    All existing items with status == 'accepted' are preserved intact.
    New items from proposal are staged with status == 'proposed'.
    """
    merged = copy.deepcopy(current_state)
    has_existing_accepted = False
    kept_accepted_count = 0
    staged_proposed_count = 0

    for sec in VALID_SECTIONS:
        existing_items = merged.get(sec, [])
        accepted_items = [copy.deepcopy(item) for item in existing_items if item.get("status") == "accepted"]
        if accepted_items:
            has_existing_accepted = True
        kept_accepted_count += len(accepted_items)

        seen_ids = {str(item.get("id")) for item in accepted_items}
        seen_keys = {_item_dedup_key(sec, item) for item in accepted_items}

        new_proposed: list[dict[str, Any]] = []
        for raw_prop in proposal.get(sec, []):
            prop_item = copy.deepcopy(raw_prop)
            prop_item["status"] = "proposed"
            key = _item_dedup_key(sec, prop_item)
            if key in seen_keys:
                continue
            if not prop_item.get("id") or str(prop_item["id"]) in seen_ids:
                prop_item["id"] = f"{sec[:3]}-prop-{uuid.uuid4().hex[:6]}"
            seen_ids.add(str(prop_item["id"]))
            seen_keys.add(key)
            new_proposed.append(prop_item)

        staged_proposed_count += len(new_proposed)
        merged[sec] = accepted_items + new_proposed

    merged["onboarding_source"] = proposal.get("onboarding_source", "heuristic")
    merged["agent_steps"] = proposal.get("agent_steps", [])
    merged["signal_strength"] = signal_strength
    merged["follow_up_questions"] = follow_up_questions
    merged["staged_proposal_meta"] = {
        "company_name": proposal.get("company_name"),
        "url": proposal.get("url"),
        "tagline": proposal.get("tagline"),
        "summary": proposal.get("summary"),
        "source": proposal.get("onboarding_source"),
    }

    # Only update top-level brand identity if there were no accepted items yet
    if not has_existing_accepted:
        merged["company_name"] = proposal.get("company_name") or merged.get("company_name")
        merged["url"] = proposal.get("url") or merged.get("url")
        merged["tagline"] = proposal.get("tagline") or merged.get("tagline")
        merged["summary"] = proposal.get("summary") or merged.get("summary")

    counts = {
        "kept_accepted": kept_accepted_count,
        "staged_proposed": staged_proposed_count,
    }
    return merged, counts


def call_gemini_for_onboarding(
    url: str,
    signals: dict[str, Any],
    notes: str | None = None,
) -> dict[str, Any] | None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    if not _try_consume_daily_gemini_quota():
        return None

    model = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    prompt = (
        "You are Qontext's Brand System Architect Agent. Analyze the target company website URL and observed signals, "
        "then propose a complete, opinionated brand & design system JSON object with explicit agent_guidance on every item.\n"
        "If the observed HTML signals are sparse or ambiguous, also include 2-3 targeted follow_up_questions to clarify aesthetic, palette, typography, or voice.\n\n"
        f"Target URL: {url}\n"
        f"Observed HTML Signals: {json.dumps(signals)}\n"
        f"Additional User Context: {notes or 'None'}\n\n"
        "Return ONLY valid JSON matching this exact structure (no markdown fences, no commentary):\n"
        "{\n"
        '  "company_name": "Company Name",\n'
        '  "tagline": "One-sentence positioning statement",\n'
        '  "summary": "Concise synthesis of visual aesthetic and design language",\n'
        '  "follow_up_questions": [\n'
        '    {"id": "palette_direction", "topic": "Colour Polarity", "question": "Targeted question for the user?", "placeholder": "Example answer"}\n'
        "  ],\n"
        '  "logos": [\n'
        '    {"name": "Primary Mark", "variant": "Dark on Light", "background": "#F7F5F0", "clearspace": "16px clearspace", "usage": "Where to place", "agent_guidance": "Precise instructions for AI agents rendering this logo"}\n'
        "  ],\n"
        '  "colors": [\n'
        '    {"name": "Color Name", "hex": "#112233", "role": "Primary Canvas / Accent / Ink", "usage": "Precise usage instruction", "agent_guidance": "Token binding & contrast constraints for agents", "confidence": 0.95}\n'
        "  ],\n"
        '  "typography": [\n'
        '    {"role": "Display & Headlines", "family": "Font Family", "fallback": "sans-serif", "weight": "600", "scale": "3rem / 1.1 line-height / -0.02em tracking", "usage": "Where and how to apply", "agent_guidance": "Exact CSS & casing rules for agents"}\n'
        "  ],\n"
        '  "voice": [\n'
        '    {"pillar": "Voice Pillar Title", "description": "How the brand speaks and why", "example": "A concrete example sentence in this voice", "agent_guidance": "Prompt instructions for LLM copy generation"}\n'
        "  ],\n"
        '  "examples": [\n'
        '    {"title": "Hero Pattern", "category": "Landing Page UI", "description": "Why this work is exemplary", "snippet": "Concrete HTML or copy snippet", "agent_guidance": "How agents should emulate this pattern"}\n'
        "  ],\n"
        '  "rules": [\n'
        '    {"category": "Typography / Colour / Voice / Layout", "do": "Specific actionable DO instruction", "dont": "Specific actionable DONT guardrail", "agent_guidance": "Automated validation rule for agents"}\n'
        "  ]\n"
        "}\n"
        "Provide 2 logos, 4-5 colors, 3 typography roles, 3 voice pillars, 2 examples, and 4 do/don't rules."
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


def call_gemini_for_guidance(
    brand: dict[str, Any],
    section: str,
    item: dict[str, Any],
    context: str | None = None,
) -> tuple[str, str]:
    """Synthesize or sharpen agent_guidance for a single brand item via Gemini REST or deterministic fallback."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    company = brand.get("company_name", "Brand")

    if api_key and _try_consume_daily_gemini_quota():
        model = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        prompt = (
            f"You are Qontext's Brand System Architect. Write a crisp, executable 2-sentence 'agent_guidance' instruction "
            f"telling coding and copywriting AI agents exactly how to apply and verify this '{section}' item for {company}.\n"
            f"Brand Summary: {brand.get('summary', '')}\n"
            f"Item JSON: {json.dumps(item)}\n"
            f"Extra Context: {context or 'Make it concrete, measurable, and enforceable.'}\n"
            "Return ONLY valid JSON: {\"agent_guidance\": \"...\"}"
        )
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json"},
        }
        try:
            with httpx.Client(timeout=12.0) as client:
                resp = client.post(
                    endpoint,
                    headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                    json=body,
                )
                resp.raise_for_status()
                data = resp.json()
                candidates = data.get("candidates", [])
                if candidates:
                    parts = candidates[0].get("content", {}).get("parts", [])
                    if parts and "text" in parts[0]:
                        parsed = _extract_json_block(parts[0]["text"])
                        guidance = str(parsed.get("agent_guidance", "")).strip()
                        if guidance:
                            return guidance, "gemini"
        except Exception:
            pass

    base_guidance = _synthesize_default_guidance(section, item, company)
    if context and context.strip():
        base_guidance = f"{base_guidance} Additional constraint: {context.strip()}."
    else:
        base_guidance = f"{base_guidance} Verify compliance before emitting final artifact."
    return base_guidance, "heuristic"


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

    detected_hex = list(signals.get("detected_hex_colors") or [])
    if notes:
        note_hexes = [h.upper() for h in re.findall(r"#(?:[0-9a-fA-F]{6})\b", notes)]
        for nh in note_hexes:
            if nh not in detected_hex:
                detected_hex.insert(0, nh)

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
        "logos": [
            {
                "name": f"{company_name} Primary Monogram",
                "variant": "Primary Mark (Dark on Light)",
                "svg": _generate_brand_monogram_svg(company_name, p_dark, p_light, p_acc),
                "background": p_light,
                "clearspace": "Minimum 16px clearspace on all sides; 24px minimum render height.",
                "usage": f"Primary navigation header, docs masthead, and light surfaces for {company_name}.",
                "agent_guidance": f"Render as inline SVG on {p_light} surfaces with 16px clearspace. Never alter the {p_acc} signal dot or stretch aspect ratio.",
                "status": "proposed",
            },
            {
                "name": f"{company_name} Inverted Lockup",
                "variant": "Inverted Mark (Light on Dark)",
                "svg": _generate_brand_monogram_svg(company_name, p_light, p_dark, p_acc),
                "background": p_dark,
                "clearspace": "Minimum 16px clearspace inside dark containers.",
                "usage": "Dark hero sections, terminal embeds, and dark footer lockups.",
                "agent_guidance": f"Use strictly on {p_dark} dark containers. Do not add drop shadows or glows.",
                "status": "proposed",
            },
        ],
        "colors": [
            {
                "name": p_dark_name,
                "hex": p_dark,
                "role": "Primary Ink & Dark Surface",
                "usage": "Headlines, primary navigation bars, and high-contrast dark containers.",
                "agent_guidance": f"Bind to primary text token on {p_light} and root canvas on dark views. Ensure >= 12:1 contrast ratio.",
                "confidence": 0.96,
                "status": "proposed",
            },
            {
                "name": p_light_name,
                "hex": p_light,
                "role": "Primary Canvas Background",
                "usage": "Default page background and breathing room around content blocks.",
                "agent_guidance": f"Use {p_light} for 80%+ of light-mode viewport area to preserve editorial breathing room.",
                "confidence": 0.95,
                "status": "proposed",
            },
            {
                "name": p_acc_name,
                "hex": p_acc,
                "role": "Brand Accent & Primary CTA",
                "usage": "Reserve for primary interactive buttons, active indicators, and key highlights (<10% surface area).",
                "agent_guidance": f"Cap {p_acc} at 1 primary CTA button and active state markers per screen. Never use for large background fills.",
                "confidence": 0.94,
                "status": "proposed",
            },
            {
                "name": p_mut_name,
                "hex": p_mut,
                "role": "Secondary Copy & Borders",
                "usage": "Supporting descriptions, captions, metadata, and subtle 1px dividers.",
                "agent_guidance": f"Use {p_mut} for secondary body text and 1px structural borders at 15% opacity.",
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
                "agent_guidance": f"Set all H1/H2 headings in '{heading_font}' sentence case with -0.025em letter-spacing.",
                "status": "proposed",
            },
            {
                "role": "UI & Longform Body",
                "family": body_font,
                "fallback": "system-ui, sans-serif",
                "weight": "400 / 500",
                "scale": "1.0rem / 1.6 line-height / -0.01em tracking",
                "usage": "Paragraph copy, form controls, navigation links, and data tables.",
                "agent_guidance": f"Apply '{body_font}' at 16px (1rem) with 60ch–70ch max line width for effortless reading.",
                "status": "proposed",
            },
            {
                "role": "Technical Tokens & Specs",
                "family": "JetBrains Mono",
                "fallback": "monospace",
                "weight": "500",
                "scale": "0.8125rem / 1.45 line-height / 0em tracking",
                "usage": "Code snippets, version tags, API keys, and numeric metrics.",
                "agent_guidance": "Enforce JetBrains Mono with tabular-nums on all code blocks, token badges, and numeric tables.",
                "status": "proposed",
            },
        ],
        "voice": [
            {
                "pillar": "Concrete & Practitioner-First",
                "description": f"Speak directly to builders and decision-makers using {company_name}'s domain vocabulary without fluff.",
                "example": f"{company_name} turns complex workflows into deterministic, reliable outcomes.",
                "agent_guidance": "Replace abstract marketing claims with concrete mechanisms, metrics, and domain nouns.",
                "status": "proposed",
            },
            {
                "pillar": "Confident Restraint",
                "description": "Let product evidence and clear metrics carry the narrative instead of hype adjectives.",
                "example": "Ship on-brand interfaces in seconds, backed by verifiable design tokens.",
                "agent_guidance": "Never use exclamation points or superlatives like 'revolutionary', 'magic', or 'unleash'.",
                "status": "proposed",
            },
            {
                "pillar": "Structured Momentum",
                "description": "Start sentences with active verbs and keep paragraphs under three lines for scannability.",
                "example": "Connect your domain, review proposed tokens, and publish directly to your agents.",
                "agent_guidance": "Keep sentences under 22 words and lead every feature bullet with an imperative verb.",
                "status": "proposed",
            },
        ],
        "examples": [
            {
                "title": f"{company_name} Hero Component Pattern",
                "category": "Landing Page UI",
                "description": f"High-contrast editorial hero block using {p_light} surface, {heading_font} headline, and {p_acc} primary trigger.",
                "snippet": (
                    f'<section class="p-8 border" style="background:{p_light};color:{p_dark}">\n'
                    f'  <span style="color:{p_acc};font-family:monospace;font-size:12px">{company_name.upper()} // DESIGN SYSTEM</span>\n'
                    f'  <h1 style="font-family:\'{heading_font}\',sans-serif;font-size:36px;margin:8px 0">{tagline}</h1>\n'
                    f"</section>"
                ),
                "agent_guidance": f"Use this exact token pairing ({p_light} canvas, {p_dark} ink, {p_acc} eyebrow/CTA) when generating landing page headers.",
                "status": "proposed",
            },
            {
                "title": f"{company_name} Changelog & Launch Note",
                "category": "Editorial Copy",
                "description": "Exemplary release announcement demonstrating practitioner-first clarity and zero fluff.",
                "snippet": f"{company_name} now syncs design tokens directly to your agent workflow. Define once, verify automatically, and ship without drift.",
                "agent_guidance": "Lead with the capability shipped in sentence 1, followed by a 3-part verb clause in sentence 2.",
                "status": "proposed",
            },
        ],
        "rules": [
            {
                "category": "Colour Discipline",
                "do": f"Anchor 85% of every viewport in {p_light} and {p_dark}, reserving {p_acc} strictly for focal actions.",
                "dont": f"Never combine {p_acc} with competing neon hues or place low-contrast text over coloured fills.",
                "agent_guidance": f"Fail validation if {p_acc} covers >10% of container background area or fails 4.5:1 text contrast.",
                "status": "proposed",
            },
            {
                "category": "Typographic Hierarchy",
                "do": f"Set {heading_font} headlines in sentence case with tight tracking (-0.025em) and clear size contrast.",
                "dont": "Never set full sentences in ALL CAPS or center-align body copy longer than two lines.",
                "agent_guidance": f"Verify H1/H2 use '{heading_font}' in sentence case and body paragraphs are left-aligned.",
                "status": "proposed",
            },
            {
                "category": "Tone of Voice",
                "do": "State capabilities with specific numbers, mechanisms, and clear user outcomes.",
                "dont": "Avoid generic AI clichés ('supercharge', 'unleash', 'next-gen magic') or multiple exclamation points.",
                "agent_guidance": "Scan generated copy against banned buzzword list and strip exclamation marks before output.",
                "status": "proposed",
            },
            {
                "category": "Component Surfaces",
                "do": "Separate cards and panels using 1px structural hairlines and consistent 24px internal padding.",
                "dont": "Do not stack heavy blurred drop-shadows or mix inconsistent border radii inside the same view.",
                "agent_guidance": "Enforce 1px solid structural borders and consistent padding tokens across all sibling cards.",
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


@app.post("/api/presets/{preset_id}/load")
def load_preset_brand(preset_id: str) -> dict[str, Any]:
    with STATE_LOCK:
        for preset in _load_seed_presets():
            if preset.get("id") == preset_id:
                state = copy.deepcopy(preset)
                state["onboarding_source"] = "preset"
                state["agent_steps"] = [
                    f"Loaded '{preset.get('company_name')}' brand home preset from curated seed library",
                    "All logos, colours, typography, voice pillars, examples, and agent guidance ready for editing",
                ]
                state["follow_up_questions"] = []
                state["signal_strength"] = "strong"
                save_brand_state(state)
                return {"brand": state}
        raise HTTPException(status_code=404, detail=f"Preset '{preset_id}' not found")


@app.post("/api/brand/reset")
def reset_brand_state() -> dict[str, Any]:
    with STATE_LOCK:
        state = _default_brand_state()
        save_brand_state(state)
        return {"brand": state}


@app.get("/api/brand")
def get_brand() -> dict[str, Any]:
    with STATE_LOCK:
        state = load_brand_state()
        return {
            "brand": state,
            "gemini_configured": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
            "gemini_model": os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"),
        }


@app.put("/api/brand/meta")
def update_brand_meta(req: BrandMetaUpdate) -> dict[str, Any]:
    if req.url is not None:
        try:
            normalized_url = normalize_url(req.url)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    else:
        normalized_url = None

    with STATE_LOCK:
        state = load_brand_state()
        if req.company_name is not None:
            state["company_name"] = req.company_name.strip()
        if normalized_url is not None:
            state["url"] = normalized_url
        if req.tagline is not None:
            state["tagline"] = req.tagline.strip()
        if req.summary is not None:
            state["summary"] = req.summary.strip()
        save_brand_state(state)
        return {"brand": state}


@app.post("/api/onboard/url")
def onboard_from_url(req: OnboardRequest, request: Request) -> dict[str, Any]:
    try:
        normalized_url = normalize_url(req.url, resolve_dns=req.fetch_live)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    _enforce_per_ip_rate_limit(_get_client_ip(request))

    combined_notes = req.notes or ""
    if req.answers:
        formatted_answers = "; ".join(f"{k}: {v}" for k, v in req.answers.items() if v and str(v).strip())
        if formatted_answers:
            combined_notes = f"{combined_notes} | Follow-up answers: {formatted_answers}".strip(" |")

    cache_key = _canonical_cache_url(normalized_url)
    notes_stripped = combined_notes.strip()
    cached_entry: dict[str, Any] | None = None
    if not notes_stripped:
        with RATE_LIMIT_LOCK:
            cached = _ONBOARD_URL_CACHE.get(cache_key)
            if cached is not None:
                cached_entry = copy.deepcopy(cached)

    steps: list[str] = [f"Normalized target URL to {normalized_url}"]
    if cached_entry is not None:
        signals = cached_entry["signals"]
        signal_strength = cached_entry["signal_strength"]
        source = cached_entry["source"]
        follow_up_questions = cached_entry["follow_up_questions"]
        steps.append(f"Loaded cached onboarding synthesis for {cache_key} (source: {source})")
        proposal = copy.deepcopy(cached_entry["proposal"])
        proposal["url"] = normalized_url
        proposal["agent_steps"] = steps
    else:
        try:
            signals = fetch_website_signals(normalized_url, allow_network=req.fetch_live)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if signals.get("fetched"):
            steps.append(
                f"Inspected live HTML DOM (found {len(signals.get('detected_hex_colors', []))} hex tokens, "
                f"{len(signals.get('detected_fonts', []))} font declarations)"
            )
        else:
            steps.append("Analyzed domain fingerprint and design heuristics")

        signal_strength, heuristic_questions = evaluate_signal_strength(signals)

        gemini_payload = call_gemini_for_onboarding(normalized_url, signals, notes=notes_stripped or None)
        if gemini_payload:
            model_name = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
            steps.append(
                f"Synthesized candidate items via Gemini ({model_name})"
            )
            source = "gemini"
            raw_proposal = gemini_payload
        else:
            steps.append(
                "Synthesized candidate items via Qontext Brand Heuristic Engine"
            )
            source = "heuristic"
            raw_proposal = build_heuristic_proposal(normalized_url, signals, notes=notes_stripped or None)

        proposal = _normalize_proposal_payload(raw_proposal, normalized_url, source, steps)

        # Determine follow-up questions: when signals are weak, ensure 2-3 follow-up questions are surfaced
        follow_up_questions = proposal.get("follow_up_questions") or []
        if signal_strength == "weak" and len(follow_up_questions) < 2:
            follow_up_questions = heuristic_questions

        if signal_strength == "weak":
            steps.append(
                f"Site signals are weak — generated {len(follow_up_questions)} follow-up questions to refine proposal"
            )

        if not notes_stripped:
            with RATE_LIMIT_LOCK:
                if len(_ONBOARD_URL_CACHE) >= MAX_ONBOARD_CACHE_ENTRIES and cache_key not in _ONBOARD_URL_CACHE:
                    oldest_key = next(iter(_ONBOARD_URL_CACHE))
                    _ONBOARD_URL_CACHE.pop(oldest_key, None)
                _ONBOARD_URL_CACHE[cache_key] = {
                    "proposal": copy.deepcopy(proposal),
                    "source": source,
                    "signals": copy.deepcopy(signals),
                    "signal_strength": signal_strength,
                    "follow_up_questions": copy.deepcopy(follow_up_questions),
                }

    with STATE_LOCK:
        current_state = load_brand_state()
        merged_state, merge_counts = merge_onboarding_proposal(
            current_state=current_state,
            proposal=proposal,
            signal_strength=signal_strength,
            follow_up_questions=follow_up_questions,
        )
        merged_state["agent_steps"].append(
            f"Staged {merge_counts['staged_proposed']} proposed items for review while preserving {merge_counts['kept_accepted']} accepted brand items"
        )
        save_brand_state(merged_state)

        return {
            "brand": merged_state,
            "proposal": proposal,
            "source": source,
            "cached": cached_entry is not None,
            "signals": signals,
            "signal_strength": signal_strength,
            "follow_up_questions": follow_up_questions,
            "merge_counts": merge_counts,
            "steps": merged_state["agent_steps"],
        }


@app.post("/api/onboard/followup")
def submit_onboarding_followup(req: FollowUpAnswerRequest, request: Request) -> dict[str, Any]:
    with STATE_LOCK:
        state = load_brand_state()
        staged_meta = state.get("staged_proposal_meta") or {}
        target_url = req.url or staged_meta.get("url") or state.get("url") or "https://qontext.ai"

    non_empty = {k: v.strip() for k, v in (req.answers or {}).items() if v and v.strip()}
    if not non_empty:
        raise HTTPException(status_code=422, detail="Please provide at least one follow-up answer")

    onboard_req = OnboardRequest(
        url=target_url,
        notes="; ".join(f"{k}: {v}" for k, v in non_empty.items()),
        fetch_live=False,
        answers=non_empty,
    )
    result = onboard_from_url(onboard_req, request)
    # Clear follow-up questions once answered and refined
    with STATE_LOCK:
        updated_state = load_brand_state()
        updated_state["follow_up_questions"] = []
        updated_state["signal_strength"] = "refined"
        updated_state["agent_steps"].append(
            f"Applied {len(non_empty)} follow-up answers to refine proposed items while keeping accepted brand items intact"
        )
        save_brand_state(updated_state)
        result["brand"] = updated_state
        result["follow_up_questions"] = []
        result["signal_strength"] = "refined"
        return result


@app.post("/api/brand/guidance/enhance")
def enhance_item_guidance(req: GuidanceEnhanceRequest, request: Request) -> dict[str, Any]:
    with STATE_LOCK:
        state_snapshot = load_brand_state()
        _, item_snapshot = _find_section_and_item(state_snapshot, req.section, req.item_id)
        item_copy = copy.deepcopy(item_snapshot)
    _enforce_per_ip_rate_limit(_get_client_ip(request))
    guidance, source = call_gemini_for_guidance(state_snapshot, req.section, item_copy, context=req.context)
    with STATE_LOCK:
        state = load_brand_state()
        _, item = _find_section_and_item(state, req.section, req.item_id)
        item["agent_guidance"] = guidance
        save_brand_state(state)
        return {
            "item": item,
            "agent_guidance": guidance,
            "source": source,
            "brand": state,
        }


@app.post("/api/brand/accept-all")
def accept_all_proposals(req: BulkAcceptRequest | None = None) -> dict[str, Any]:
    with STATE_LOCK:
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
    accepted_logos = [l for l in state.get("logos", []) if l.get("status") == "accepted"] or state.get("logos", [])
    accepted_colors = [c for c in state.get("colors", []) if c.get("status") == "accepted"] or state.get("colors", [])
    accepted_typo = [t for t in state.get("typography", []) if t.get("status") == "accepted"] or state.get("typography", [])
    accepted_voice = [v for v in state.get("voice", []) if v.get("status") == "accepted"] or state.get("voice", [])
    accepted_examples = [e for e in state.get("examples", []) if e.get("status") == "accepted"] or state.get("examples", [])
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
        "## 1. Logo System & Mark Guidance",
    ]
    for l in accepted_logos:
        md_lines.append(
            f"- **{l['name']}** ({l.get('variant', 'Primary')}) — Surface `{l.get('background', '#F7F5F0')}` | "
            f"Clearspace: {l.get('clearspace', '')} | Usage: {l.get('usage', '')}\n"
            f"  - *Agent Guidance*: {l.get('agent_guidance', '')}"
        )
    md_lines.append("\n## 2. Colour System")
    for c in accepted_colors:
        md_lines.append(
            f"- **{c['name']}** (`{c['hex']}`) — *{c['role']}*: {c['usage']}\n"
            f"  - *Agent Guidance*: {c.get('agent_guidance', '')}"
        )
    md_lines.append("\n## 3. Typography Hierarchy")
    for t in accepted_typo:
        md_lines.append(
            f"- **{t['role']}**: `{t['family']}` ({t['fallback']}) | Weight `{t['weight']}` | Scale `{t['scale']}` — {t['usage']}\n"
            f"  - *Agent Guidance*: {t.get('agent_guidance', '')}"
        )
    md_lines.append("\n## 4. Tone of Voice Pillars")
    for v in accepted_voice:
        md_lines.append(
            f"- **{v['pillar']}**: {v['description']} *(e.g. \"{v['example']}\")*\n"
            f"  - *Agent Guidance*: {v.get('agent_guidance', '')}"
        )
    md_lines.append("\n## 5. Exemplary Work & Reference Snippets")
    for e in accepted_examples:
        md_lines.append(
            f"- **{e['title']}** [{e.get('category', 'Pattern')}]: {e.get('description', '')}\n"
            f"  - *Agent Guidance*: {e.get('agent_guidance', '')}"
        )
    md_lines.append("\n## 6. Do / Don't Guardrails")
    for r in accepted_rules:
        md_lines.append(
            f"- **[{r['category']}] DO**: {r['do']} | **DON'T**: {r['dont']}\n"
            f"  - *Agent Guidance*: {r.get('agent_guidance', '')}"
        )

    return {
        "company_name": state.get("company_name"),
        "url": state.get("url"),
        "counts": {
            "accepted_logos": len([l for l in state.get("logos", []) if l.get("status") == "accepted"]),
            "accepted_colors": len([c for c in state.get("colors", []) if c.get("status") == "accepted"]),
            "accepted_typography": len([t for t in state.get("typography", []) if t.get("status") == "accepted"]),
            "accepted_voice": len([v for v in state.get("voice", []) if v.get("status") == "accepted"]),
            "accepted_examples": len([e for e in state.get("examples", []) if e.get("status") == "accepted"]),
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
                "logos": accepted_logos,
                "colors": accepted_colors,
                "typography": accepted_typo,
                "voice": accepted_voice,
                "examples": accepted_examples,
                "rules": accepted_rules,
            },
        },
    }


def _find_section_and_item(
    state: dict[str, Any], section: str, item_id: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if section not in VALID_SECTIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid section '{section}'. Must be one of {sorted(VALID_SECTIONS)}",
        )
    items: list[dict[str, Any]] = state.get(section, [])
    for item in items:
        if item.get("id") == item_id:
            return items, item
    raise HTTPException(status_code=404, detail=f"Item '{item_id}' not found in section '{section}'")


@app.patch("/api/brand/{section}/{item_id}")
def update_section_item(section: str, item_id: str, req: ItemUpdateRequest) -> dict[str, Any]:
    with STATE_LOCK:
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
        if "background" in updates:
            bg_val = updates["background"].strip().upper()
            if not bg_val.startswith("#"):
                bg_val = "#" + bg_val
            if re.match(r"^#[0-9A-F]{6}$", bg_val):
                updates["background"] = bg_val
        if section == "logos" and "svg" in updates:
            company_name = state.get("company_name", "Brand")
            fallback_svg = _generate_brand_monogram_svg(company_name, "#0B0C0E", "#F7F5F0", "#FF4F1F")
            updates["svg"] = sanitize_svg(str(updates["svg"] or ""), fallback_svg=fallback_svg)

        for k, v in updates.items():
            item[k] = v.strip() if isinstance(v, str) else v

        save_brand_state(state)
        return {"item": item, "brand": state}


@app.post("/api/brand/{section}/{item_id}/accept")
def accept_section_item(section: str, item_id: str, req: ItemUpdateRequest | None = None) -> dict[str, Any]:
    body = req.model_dump(exclude_none=True) if req else {}
    body["status"] = "accepted"
    return update_section_item(section, item_id, ItemUpdateRequest(**body))


@app.post("/api/brand/{section}")
def add_section_item(section: str, req: ItemUpdateRequest) -> dict[str, Any]:
    if section not in VALID_SECTIONS:
        raise HTTPException(status_code=400, detail=f"Invalid section '{section}'")
    with STATE_LOCK:
        state = load_brand_state()
        payload = req.model_dump(exclude_none=True)
        new_id = f"{section[:3]}-{uuid.uuid4().hex[:6]}"
        company_name = state.get("company_name", "Brand")

        if section == "logos":
            bg_val = str(payload.get("background", "#F7F5F0")).strip().upper()
            if not bg_val.startswith("#"):
                bg_val = "#" + bg_val
            if not re.match(r"^#[0-9A-F]{6}$", bg_val):
                bg_val = "#F7F5F0"
            fallback_svg = _generate_brand_monogram_svg(company_name, "#0B0C0E", "#F7F5F0", "#FF4F1F")
            svg_val = sanitize_svg(str(payload.get("svg") or "").strip(), fallback_svg=fallback_svg)
            item = {
                "id": new_id,
                "name": payload.get("name") or f"{company_name} Mark",
                "variant": payload.get("variant") or "Secondary Lockup",
                "svg": svg_val,
                "background": bg_val,
                "clearspace": payload.get("clearspace") or "Minimum 16px clearspace on all sides.",
                "usage": payload.get("usage") or "Brand header, avatar badge, or watermark attribution.",
                "agent_guidance": payload.get("agent_guidance") or "",
                "status": payload.get("status") if payload.get("status") in VALID_STATUSES else "accepted",
            }
        elif section == "colors":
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
                "agent_guidance": payload.get("agent_guidance") or "",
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
                "agent_guidance": payload.get("agent_guidance") or "",
                "status": payload.get("status") if payload.get("status") in VALID_STATUSES else "accepted",
            }
        elif section == "voice":
            item = {
                "id": new_id,
                "pillar": payload.get("pillar") or "Clear & Direct",
                "description": payload.get("description") or "Write with precision and zero filler.",
                "example": payload.get("example") or "Every token is verified before release.",
                "agent_guidance": payload.get("agent_guidance") or "",
                "status": payload.get("status") if payload.get("status") in VALID_STATUSES else "accepted",
            }
        elif section == "examples":
            item = {
                "id": new_id,
                "title": payload.get("title") or "Canonical UI / Copy Specimen",
                "category": payload.get("category") or "Component Pattern",
                "description": payload.get("description") or "Reference implementation showing brand tokens in action.",
                "snippet": payload.get("snippet") or f"<div class=\"brand-card\">{company_name}</div>",
                "agent_guidance": payload.get("agent_guidance") or "",
                "status": payload.get("status") if payload.get("status") in VALID_STATUSES else "accepted",
            }
        else:
            item = {
                "id": new_id,
                "category": payload.get("category") or "General",
                "do": payload.get("do") or "Use approved brand tokens and clear hierarchy.",
                "dont": payload.get("dont") or "Do not introduce unverified styles.",
                "agent_guidance": payload.get("agent_guidance") or "",
                "status": payload.get("status") if payload.get("status") in VALID_STATUSES else "accepted",
            }

        if not item.get("agent_guidance"):
            item["agent_guidance"] = _synthesize_default_guidance(section, item, company_name)

        state.setdefault(section, []).append(item)
        save_brand_state(state)
        return {"item": item, "brand": state}


@app.delete("/api/brand/{section}/{item_id}")
def delete_section_item(section: str, item_id: str) -> dict[str, Any]:
    with STATE_LOCK:
        state = load_brand_state()
        items, item = _find_section_and_item(state, section, item_id)
        items.remove(item)
        save_brand_state(state)
        return {"deleted": item_id, "brand": state}
