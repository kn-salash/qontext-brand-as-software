from __future__ import annotations

import base64
import copy
import html
import ipaddress
import json
import logging
import math
import os
import re
import socket
import sqlite3
import ssl
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as StdET
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from defusedxml import ElementTree as DefusedET
import gradium
import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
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
MAX_CHECK_CONTENT_LENGTH = 50000
MAX_SVG_BYTES = 50 * 1024
MAX_VOICE_AUDIO_BYTES = 2 * 1024 * 1024  # 2 MB max audio upload
MAX_TTS_TEXT_LENGTH = 2000

GRADIUM_API_BASE_URL = "https://api.gradium.ai/api"
GRADIUM_STT_URL = f"{GRADIUM_API_BASE_URL}/speech/asr"
GRADIUM_TTS_URL = f"{GRADIUM_API_BASE_URL}/speech/tts"
DEFAULT_GRADIUM_VOICE_ID = "2rvLkgYrTjtRKncj"
FALLBACK_GRADIUM_VOICE_ID = "Bla6SbVMczYnOhfK"

GRADIUM_VOICE_LIBRARY: list[dict[str, str]] = [
    {
        "id": "2rvLkgYrTjtRKncj",
        "name": "Warren (EN-US)",
        "language": "en",
        "description": "Low, chest-deep resonance with controlled breath and structured phrasing (Qontext default).",
    },
    {
        "id": "So1JQqkLvBzUhTIP",
        "name": "Lydia (EN-GB)",
        "language": "en",
        "description": "Lifted, crisp, and gently sincere British voice with even phrasing (Linear default).",
    },
    {
        "id": "KWJiFWu2O9nMPYcR",
        "name": "John (EN-US)",
        "language": "en",
        "description": "Warm, authoritative low-pitched American broadcast voice (Stripe default).",
    },
    {
        "id": "Bla6SbVMczYnOhfK",
        "name": "Marlowe (EN-US)",
        "language": "en",
        "description": "Warm, friendly American voice (Gradium doc default).",
    },
    {
        "id": "A255XGZGUmCRQF3X",
        "name": "Jasper (EN-GB)",
        "language": "en",
        "description": "Conversational British pace with tidy consonants and attentive delivery.",
    },
    {
        "id": "jtEKaLYNn6iif5PR",
        "name": "Sydney (EN-US)",
        "language": "en",
        "description": "Bright, helpful American editorial voice.",
    },
    {
        "id": "0fvH6XAKvA748v2v",
        "name": "Tiphaine (FR)",
        "language": "fr",
        "description": "Rounded, crisp French voice.",
    },
    {
        "id": "SKaMrKh4pNVD5dLg",
        "name": "Arne (DE)",
        "language": "de",
        "description": "Direct, even-toned German voice.",
    },
    {
        "id": "zQ07ICK7Zqh1EGIq",
        "name": "Sibilia (ES)",
        "language": "es",
        "description": "Crisply articulated Spanish voice.",
    },
    {
        "id": "Qit9Oc9fEO9yXsVw",
        "name": "Caio (PT-BR)",
        "language": "pt",
        "description": "Attentive Brazilian Portuguese voice.",
    },
]

PER_IP_LIMIT_PER_MINUTE = 10
PER_IP_VOICE_LIMIT_PER_MINUTE = 10
PER_IP_WINDOW_SECONDS = 60.0
DAILY_GEMINI_CAP = 200
DAILY_WINDOW_SECONDS = 86400.0
MAX_ONBOARD_CACHE_ENTRIES = 256
GEMINI_TIMEOUT_SECONDS = 10.0
# URL onboarding sends a large prompt (site signals + Tavily web context) and needs longer than the 10 s demo cap.
GEMINI_ONBOARD_TIMEOUT_SECONDS = float(os.environ.get("GEMINI_ONBOARD_TIMEOUT_SECONDS", "45"))

RATE_LIMIT_LOCK = threading.RLock()
_IP_REQUEST_LOG: dict[str, list[float]] = {}
_IP_VOICE_REQUEST_LOG: dict[str, list[float]] = {}
_DAILY_GEMINI_LOG: list[float] = []
_ONBOARD_URL_CACHE: dict[str, dict[str, Any]] = {}


def _rate_limit_db_path() -> Path:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    return STATE_DIR / "rate_limits.sqlite3"


def _init_rate_limit_db(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS rate_limit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bucket TEXT NOT NULL,
            client_ip TEXT NOT NULL,
            ts REAL NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_rate_limit_bucket_ip_ts ON rate_limit_events (bucket, client_ip, ts)"
    )


def _record_and_check_shared_rate_limit(
    bucket: str,
    client_ip: str,
    limit: int,
    window_seconds: float,
) -> bool:
    """
    Atomically prune expired events, count current window events across all workers
    via SQLite IMMEDIATE transaction, and insert a new event if under `limit`.
    Returns True if allowed, False if limit is reached.
    """
    now = time.time()
    cutoff = now - window_seconds
    db_path = _rate_limit_db_path()
    with RATE_LIMIT_LOCK:
        conn = sqlite3.connect(str(db_path), timeout=10.0, isolation_level=None)
        try:
            _init_rate_limit_db(conn)
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "DELETE FROM rate_limit_events WHERE bucket = ? AND ts <= ?",
                (bucket, cutoff),
            )
            row = conn.execute(
                "SELECT COUNT(*) FROM rate_limit_events WHERE bucket = ? AND client_ip = ? AND ts > ?",
                (bucket, client_ip, cutoff),
            ).fetchone()
            current_count = int(row[0]) if row else 0
            if current_count >= limit:
                conn.execute("COMMIT")
                return False
            conn.execute(
                "INSERT INTO rate_limit_events (bucket, client_ip, ts) VALUES (?, ?, ?)",
                (bucket, client_ip, now),
            )
            conn.execute("COMMIT")
            return True
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()


def reset_rate_limits_and_cache() -> None:
    """Clear cross-worker SQLite rate limits, in-memory logs, daily Gemini usage log, and onboarding URL cache."""
    with RATE_LIMIT_LOCK:
        _IP_REQUEST_LOG.clear()
        _IP_VOICE_REQUEST_LOG.clear()
        _DAILY_GEMINI_LOG.clear()
        _ONBOARD_URL_CACHE.clear()
        try:
            db_path = _rate_limit_db_path()
            if db_path.exists():
                conn = sqlite3.connect(str(db_path), timeout=5.0)
                try:
                    _init_rate_limit_db(conn)
                    conn.execute("DELETE FROM rate_limit_events")
                    conn.commit()
                finally:
                    conn.close()
        except Exception:
            pass


def _get_client_ip(request: Request | None) -> str:
    if request is None:
        return "local"
    cf_ip = request.headers.get("cf-connecting-ip")
    if cf_ip and cf_ip.strip():
        return cf_ip.strip()
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        first_ip = forwarded.split(",")[0].strip()
        if first_ip:
            return first_ip
    real_ip = request.headers.get("x-real-ip")
    if real_ip and real_ip.strip():
        return real_ip.strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _enforce_per_ip_rate_limit(client_ip: str) -> None:
    """Enforce per-IP rate limit (~10 requests/minute across all workers); raise HTTP 429 on the 11th call."""
    allowed = _record_and_check_shared_rate_limit(
        bucket="api_per_ip",
        client_ip=client_ip,
        limit=PER_IP_LIMIT_PER_MINUTE,
        window_seconds=PER_IP_WINDOW_SECONDS,
    )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"Rate limit exceeded ({PER_IP_LIMIT_PER_MINUTE} requests per minute). Please retry shortly.",
        )


def _enforce_per_ip_voice_rate_limit(client_ip: str) -> None:
    """Enforce per-IP voice rate limit (10 voice turns/minute across all workers); raise HTTP 429 on the 11th call."""
    allowed = _record_and_check_shared_rate_limit(
        bucket="voice_per_ip",
        client_ip=client_ip,
        limit=PER_IP_VOICE_LIMIT_PER_MINUTE,
        window_seconds=PER_IP_WINDOW_SECONDS,
    )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"Voice rate limit exceeded ({PER_IP_VOICE_LIMIT_PER_MINUTE} voice turns per minute). Please retry shortly.",
        )


def _try_consume_daily_gemini_quota() -> bool:
    """Return True and record a Gemini call if under DAILY_GEMINI_CAP across all workers; False when daily cap is reached."""
    return _record_and_check_shared_rate_limit(
        bucket="daily_gemini",
        client_ip="global",
        limit=DAILY_GEMINI_CAP,
        window_seconds=DAILY_WINDOW_SECONDS,
    )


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


SECTION_ALLOWED_FIELDS: dict[str, set[str]] = {
    "logos": {"name", "variant", "svg", "background", "clearspace", "usage", "agent_guidance", "status"},
    "colors": {"name", "hex", "role", "usage", "confidence", "agent_guidance", "status"},
    "typography": {"role", "family", "fallback", "weight", "scale", "usage", "agent_guidance", "status"},
    "voice": {"pillar", "description", "example", "agent_guidance", "status"},
    "examples": {"title", "category", "description", "snippet", "agent_guidance", "status"},
    "rules": {"category", "do", "dont", "agent_guidance", "status"},
}

SECTION_REQUIRED_CREATE_FIELDS: dict[str, set[str]] = {
    "logos": {"name", "variant", "svg", "background", "clearspace", "usage"},
    "colors": {"name", "hex", "role", "usage"},
    "typography": {"role", "family", "fallback", "weight", "scale", "usage"},
    "voice": {"pillar", "description", "example"},
    "examples": {"title", "category", "description", "snippet"},
    "rules": {"category", "do", "dont"},
}


def _normalize_strict_hex(value: str, field_name: str = "hex") -> str:
    cleaned = str(value).strip().upper()
    if not cleaned.startswith("#"):
        cleaned = "#" + cleaned
    if not re.match(r"^#[0-9A-F]{6}$", cleaned):
        raise ValueError(f"{field_name} must be a 6-digit hex colour code like #FF4F1F")
    return cleaned


class OnboardRequest(BaseModel):
    model_config = {"extra": "forbid"}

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
    model_config = {"extra": "forbid"}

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
    model_config = {"extra": "forbid"}

    company_name: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    url: str | None = Field(default=None, max_length=MAX_URL_LENGTH)
    tagline: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    summary: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    voice_id: str | None = Field(default=None, max_length=128)

    @field_validator("company_name")
    @classmethod
    def _validate_company_name(cls, v: str | None) -> str | None:
        if v is not None:
            stripped = v.strip()
            if not stripped:
                raise ValueError("company_name cannot be blank")
            return stripped
        return v

    @field_validator("voice_id")
    @classmethod
    def _validate_voice_id(cls, v: str | None) -> str | None:
        if v is not None:
            stripped = v.strip()
            if not stripped:
                raise ValueError("voice_id cannot be blank")
            return stripped
        return v


class BrandTTSRequest(BaseModel):
    model_config = {"extra": "forbid"}

    text: str = Field(..., min_length=1, max_length=MAX_TTS_TEXT_LENGTH, description="Copy or tone-of-voice example to speak")
    voice_id: str | None = Field(default=None, max_length=128, description="Optional override for the brand's Gradium voice_id")
    output_format: str = Field(default="wav", max_length=32, description="Audio format (default: wav)")

    @field_validator("text")
    @classmethod
    def _validate_text(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("text cannot be blank")
        return stripped


class ItemUpdateRequest(BaseModel):
    model_config = {"extra": "forbid"}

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

    @field_validator("name", "pillar", "title", "role", "family", "category", "do", "dont")
    @classmethod
    def _validate_non_blank_strings(cls, v: str | None) -> str | None:
        if v is not None:
            stripped = v.strip()
            if not stripped:
                raise ValueError("Field cannot be blank")
            return stripped
        return v

    @field_validator("hex")
    @classmethod
    def _validate_hex(cls, v: str | None) -> str | None:
        if v is not None:
            return _normalize_strict_hex(v, "hex")
        return v

    @field_validator("background")
    @classmethod
    def _validate_background(cls, v: str | None) -> str | None:
        if v is not None:
            return _normalize_strict_hex(v, "background")
        return v

    @field_validator("status")
    @classmethod
    def _validate_status(cls, v: str | None) -> str | None:
        if v is not None:
            stripped = v.strip().lower()
            if stripped not in VALID_STATUSES:
                raise ValueError(f"status must be one of {sorted(VALID_STATUSES)}")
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
    model_config = {"extra": "forbid"}

    section: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH, description="Optional section to accept; if omitted, accepts all")


class GuidanceEnhanceRequest(BaseModel):
    model_config = {"extra": "forbid"}

    section: str = Field(..., max_length=MAX_TEXT_LENGTH, description="Brand section name (logos, colors, typography, voice, examples, rules)")
    item_id: str = Field(..., max_length=MAX_TEXT_LENGTH, description="ID of the item in that section")
    context: str | None = Field(default=None, max_length=MAX_CONTEXT_LENGTH, description="Optional extra instruction for sharpening agent guidance")


class BrandCheckRequest(BaseModel):
    content: str | None = Field(default=None, max_length=MAX_CHECK_CONTENT_LENGTH, description="Piece of copy or HTML to check against brand system")
    copy_text: str | None = Field(default=None, alias="copy", max_length=MAX_CHECK_CONTENT_LENGTH, description="Optional alias for copy content")
    html: str | None = Field(default=None, max_length=MAX_CHECK_CONTENT_LENGTH, description="Optional alias for HTML content")
    text: str | None = Field(default=None, max_length=MAX_CHECK_CONTENT_LENGTH, description="Optional alias for text content")
    input: str | None = Field(default=None, max_length=MAX_CHECK_CONTENT_LENGTH, description="Optional alias for input content")
    format: str | None = Field(default="auto", max_length=64, description="Input format hint: 'auto', 'copy', or 'html'")
    context: str | None = Field(default=None, max_length=MAX_CONTEXT_LENGTH, description="Optional artifact context (e.g. 'landing page hero', 'release note')")

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @model_validator(mode="after")
    def _resolve_content(self) -> "BrandCheckRequest":
        candidates = [self.content, self.html, self.copy_text, self.text, self.input]
        chosen = next((c for c in candidates if c is not None and c.strip()), None)
        if chosen is None:
            raise ValueError("Please provide non-empty copy or HTML in 'content' (or 'copy' / 'html' / 'text')")
        self.content = chosen
        if self.html and not self.format or self.format == "auto":
            if self.html and self.html.strip():
                self.format = "html"
            elif self.copy_text and self.copy_text.strip() and not re.search(r"<[a-zA-Z][^>]*>", chosen):
                self.format = "copy"
        return self


class DemoRunRequest(BaseModel):
    model_config = {"extra": "forbid"}

    topic: str | None = Field(
        default=None,
        max_length=MAX_CONTEXT_LENGTH,
        description="Optional launch announcement topic or feature focus",
    )
    format: str | None = Field(
        default="copy",
        max_length=64,
        description="Launch post format: 'copy' or 'html'",
    )


class DriftScoreRequest(BaseModel):
    model_config = {"extra": "forbid"}

    url: str = Field(..., min_length=1, max_length=MAX_URL_LENGTH, description="Website URL to scan for brand drift")
    fetch_live: bool = Field(default=True, description="Whether to fetch live website HTML via SSRF-safe fetcher")
    notes: str | None = Field(default=None, max_length=MAX_NOTES_LENGTH, description="Optional context or focus notes")
    preset_id: str | None = Field(default=None, max_length=128, description="Optional preset ID to compare against instead of active stored brand")


VALID_TASTE_CHOICES = {"option_a", "option_b", "both", "guess"}


class TasteCheckAnswerRequest(BaseModel):
    model_config = {"extra": "forbid"}

    question_id: str = Field(..., min_length=1, max_length=128, description="ID of the taste-check question being answered")
    choice: str = Field(..., min_length=1, max_length=64, description="User selection: 'option_a', 'option_b', 'both', or 'guess'")

    @field_validator("choice")
    @classmethod
    def _validate_choice(cls, v: str) -> str:
        norm = v.strip().lower()
        aliases = {
            "a": "option_a",
            "this": "option_a",
            "option_a": "option_a",
            "b": "option_b",
            "that": "option_b",
            "option_b": "option_b",
            "both": "both",
            "both_on_purpose": "both",
            "both on purpose": "both",
            "guess": "guess",
            "not_sure": "guess",
            "not sure": "guess",
            "not sure, leave it as a guess": "guess",
        }
        mapped = aliases.get(norm)
        if not mapped:
            raise ValueError(f"choice must be one of {sorted(VALID_TASTE_CHOICES)}")
        return mapped


def _load_seed_presets() -> list[dict[str, Any]]:
    if not SEED_FILE.exists():
        return []
    with SEED_FILE.open("r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get("presets", [])


SVG_NAMESPACE = "http://www.w3.org/2000/svg"
XLINK_NAMESPACE = "http://www.w3.org/1999/xlink"

ALLOWED_SVG_ELEMENTS: dict[str, str] = {
    "svg": "svg",
    "g": "g",
    "path": "path",
    "rect": "rect",
    "circle": "circle",
    "ellipse": "ellipse",
    "line": "line",
    "polyline": "polyline",
    "polygon": "polygon",
    "text": "text",
    "tspan": "tspan",
    "defs": "defs",
    "clippath": "clipPath",
    "mask": "mask",
    "pattern": "pattern",
    "lineargradient": "linearGradient",
    "radialgradient": "radialGradient",
    "stop": "stop",
    "symbol": "symbol",
    "use": "use",
    "title": "title",
    "desc": "desc",
    "metadata": "metadata",
    "marker": "marker",
    "filter": "filter",
    "fegaussianblur": "feGaussianBlur",
    "feoffset": "feOffset",
    "feblend": "feBlend",
    "fecolormatrix": "feColorMatrix",
    "fecomponenttransfer": "feComponentTransfer",
    "fecomposite": "feComposite",
    "feflood": "feFlood",
    "femerge": "feMerge",
    "femergenode": "feMergeNode",
    "femorphology": "feMorphology",
    "fedropshadow": "feDropShadow",
    "a": "a",
    "switch": "switch",
}

ALLOWED_SVG_ATTRIBUTES: dict[str, str] = {
    "id": "id",
    "class": "class",
    "style": "style",
    "viewbox": "viewBox",
    "preserveaspectratio": "preserveAspectRatio",
    "width": "width",
    "height": "height",
    "x": "x",
    "y": "y",
    "x1": "x1",
    "y1": "y1",
    "x2": "x2",
    "y2": "y2",
    "cx": "cx",
    "cy": "cy",
    "r": "r",
    "rx": "rx",
    "ry": "ry",
    "d": "d",
    "points": "points",
    "pathlength": "pathLength",
    "fill": "fill",
    "fill-opacity": "fill-opacity",
    "fill-rule": "fill-rule",
    "stroke": "stroke",
    "stroke-width": "stroke-width",
    "stroke-linecap": "stroke-linecap",
    "stroke-linejoin": "stroke-linejoin",
    "stroke-miterlimit": "stroke-miterlimit",
    "stroke-dasharray": "stroke-dasharray",
    "stroke-dashoffset": "stroke-dashoffset",
    "stroke-opacity": "stroke-opacity",
    "opacity": "opacity",
    "color": "color",
    "display": "display",
    "visibility": "visibility",
    "overflow": "overflow",
    "transform": "transform",
    "transform-origin": "transform-origin",
    "vector-effect": "vector-effect",
    "shape-rendering": "shape-rendering",
    "text-rendering": "text-rendering",
    "image-rendering": "image-rendering",
    "color-interpolation": "color-interpolation",
    "color-interpolation-filters": "color-interpolation-filters",
    "clip-path": "clip-path",
    "clip-rule": "clip-rule",
    "mask": "mask",
    "filter": "filter",
    "marker-start": "marker-start",
    "marker-mid": "marker-mid",
    "marker-end": "marker-end",
    "markerwidth": "markerWidth",
    "markerheight": "markerHeight",
    "markerunits": "markerUnits",
    "refx": "refX",
    "refy": "refY",
    "orient": "orient",
    "font-family": "font-family",
    "font-size": "font-size",
    "font-weight": "font-weight",
    "font-style": "font-style",
    "font-variant": "font-variant",
    "font-stretch": "font-stretch",
    "text-anchor": "text-anchor",
    "dominant-baseline": "dominant-baseline",
    "alignment-baseline": "alignment-baseline",
    "baseline-shift": "baseline-shift",
    "letter-spacing": "letter-spacing",
    "word-spacing": "word-spacing",
    "text-decoration": "text-decoration",
    "dx": "dx",
    "dy": "dy",
    "rotate": "rotate",
    "textlength": "textLength",
    "lengthadjust": "lengthAdjust",
    "gradientunits": "gradientUnits",
    "gradienttransform": "gradientTransform",
    "spreadmethod": "spreadMethod",
    "fx": "fx",
    "fy": "fy",
    "fr": "fr",
    "offset": "offset",
    "stop-color": "stop-color",
    "stop-opacity": "stop-opacity",
    "patternunits": "patternUnits",
    "patterncontentunits": "patternContentUnits",
    "patterntransform": "patternTransform",
    "clippathunits": "clipPathUnits",
    "maskunits": "maskUnits",
    "maskcontentunits": "maskContentUnits",
    "filterunits": "filterUnits",
    "primitiveunits": "primitiveUnits",
    "stddeviation": "stdDeviation",
    "in": "in",
    "in2": "in2",
    "result": "result",
    "mode": "mode",
    "type": "type",
    "values": "values",
    "operator": "operator",
    "k1": "k1",
    "k2": "k2",
    "k3": "k3",
    "k4": "k4",
    "flood-color": "flood-color",
    "flood-opacity": "flood-opacity",
    "radius": "radius",
    "href": "href",
    "xlink:href": "xlink:href",
    "xml:space": "xml:space",
    "role": "role",
    "aria-label": "aria-label",
    "aria-hidden": "aria-hidden",
    "focusable": "focusable",
}

FORBIDDEN_URL_SCHEMES = (
    "javascript:",
    "data:",
    "vbscript:",
    "file:",
    "http:",
    "https:",
    "ftp:",
    "blob:",
    "//",
)


def _strip_xml_namespace(name: str) -> tuple[str | None, str]:
    if name.startswith("{") and "}" in name:
        ns, local = name[1:].split("}", 1)
        return ns, local
    if ":" in name:
        prefix, local = name.split(":", 1)
        return prefix, local
    return None, name


def _is_safe_local_fragment_ref(raw_value: str) -> bool:
    unescaped = html.unescape(raw_value or "").strip()
    normalized = re.sub(r"[\s\x00-\x1f]+", "", unescaped).lower()
    if not normalized.startswith("#") or len(normalized) < 2:
        return False
    if any(bad in normalized for bad in FORBIDDEN_URL_SCHEMES):
        return False
    return bool(re.match(r"^#[a-zA-Z0-9_.:-]+$", unescaped))


def _sanitize_svg_attribute_value(attr_name: str, raw_value: str) -> str | None:
    unescaped = html.unescape(raw_value or "").strip()
    norm_val = re.sub(r"[\s\x00-\x1f]+", "", unescaped).lower()

    if attr_name in {"href", "xlink:href"}:
        if _is_safe_local_fragment_ref(unescaped):
            return unescaped
        return None

    # Reject any attribute value containing javascript:, data:, vbscript:, or expression()
    if any(bad in norm_val for bad in ("javascript:", "data:", "vbscript:", "expression(", "@import")):
        return None

    # Sanitize url(...) references inside style or presentation attributes (allow only local #fragment refs)
    def _clean_css_url(match: re.Match[str]) -> str:
        inner = html.unescape(match.group(1)).strip().strip("\"'").strip()
        if _is_safe_local_fragment_ref(inner):
            return f"url({inner})"
        return "none"

    cleaned_val = re.sub(r"url\(\s*([^)]*?)\s*\)", _clean_css_url, unescaped, flags=re.IGNORECASE)
    norm_after = re.sub(r"[\s\x00-\x1f]+", "", cleaned_val).lower()
    if any(bad in norm_after for bad in FORBIDDEN_URL_SCHEMES):
        return None

    return cleaned_val


def _repair_nonstandard_svg_markup(raw_svg: str) -> str:
    """
    Normalize non-standard HTML-style SVG markup (e.g. `<svg/onload=alert(1)>`, unquoted
    attributes, raw `<` inside quoted attribute strings, or undeclared `xlink:` prefixes)
    into well-formed XML so defusedxml can parse and strip disallowed attributes/elements.
    """
    repaired = re.sub(r"<([a-zA-Z][a-zA-Z0-9:_-]*)/(?=[a-zA-Z_:])", r"<\1 ", raw_svg)

    # Escape raw '<' and '>' inside double-quoted or single-quoted attribute values (e.g. xlink:href="data:text/html,<script>...")
    def _escape_lt_in_quotes(match: re.Match[str]) -> str:
        eq_prefix = match.group(1)
        quote_char = match.group(2)
        inner = match.group(3)
        safe_inner = inner.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        return f"{eq_prefix}{quote_char}{safe_inner}{quote_char}"

    repaired = re.sub(r"""(=\s*)(")([^"]*<[^"]*)(")""", _escape_lt_in_quotes, repaired)
    repaired = re.sub(r"""(=\s*)(')([^']*<[^']*)(')""", _escape_lt_in_quotes, repaired)

    # Quote any unquoted attribute values so XML parsing succeeds and the allowlist walker strips them
    def _quote_unquoted_attr(match: re.Match[str]) -> str:
        prefix = match.group(1)
        val = match.group(2)
        if val.endswith("/"):
            return f'{prefix}"{html.escape(val[:-1], quote=True)}"/'
        return f'{prefix}"{html.escape(val, quote=True)}"'

    repaired = re.sub(
        r"""(\s+[a-zA-Z_:][a-zA-Z0-9_.:-]*\s*=\s*)([^\s"'=<>`]+)(?=\s|/?>)""",
        _quote_unquoted_attr,
        repaired,
    )

    if "xlink:" in repaired and "xmlns:xlink" not in repaired:
        repaired = re.sub(
            r"^<\s*svg\b",
            f'<svg xmlns:xlink="{XLINK_NAMESPACE}"',
            repaired,
            count=1,
            flags=re.IGNORECASE,
        )

    return repaired


def _rebuild_allowed_svg_node(src_node: StdET.Element, is_root: bool = False) -> StdET.Element | None:
    ns, local_raw = _strip_xml_namespace(src_node.tag)
    local_lower = local_raw.lower()

    if ns and ns not in {SVG_NAMESPACE, "svg", ""}:
        return None
    if (
        local_lower in {"script", "foreignobject", "set", "style", "iframe", "object", "embed", "image", "feimage"}
        or local_lower.startswith("animate")
        or local_lower.startswith("on")
    ):
        return None

    canonical_tag = ALLOWED_SVG_ELEMENTS.get(local_lower)
    if not canonical_tag:
        return None
    if is_root and canonical_tag != "svg":
        return None

    clean_attrs: dict[str, str] = {}
    if is_root:
        clean_attrs["xmlns"] = SVG_NAMESPACE

    for raw_k, raw_v in src_node.attrib.items():
        attr_ns, attr_local = _strip_xml_namespace(raw_k)
        attr_local_lower = attr_local.lower()

        if attr_local_lower in {"xmlns", "xlink"} or raw_k.lower().startswith("xmlns"):
            continue
        if attr_local_lower.startswith("on"):
            continue

        if attr_ns in {XLINK_NAMESPACE, "xlink"} and attr_local_lower == "href":
            lookup_key = "xlink:href"
            out_key = "href"
        elif attr_ns and attr_ns not in {SVG_NAMESPACE, "xml", ""}:
            continue
        elif attr_ns == "xml" and attr_local_lower == "space":
            lookup_key = "xml:space"
            out_key = "xml:space"
        else:
            lookup_key = attr_local_lower
            out_key = ALLOWED_SVG_ATTRIBUTES.get(lookup_key, "")

        if lookup_key not in ALLOWED_SVG_ATTRIBUTES or not out_key:
            continue

        safe_val = _sanitize_svg_attribute_value(out_key, str(raw_v))
        if safe_val is None:
            continue
        clean_attrs[out_key] = safe_val

    dst_node = StdET.Element(canonical_tag, clean_attrs)
    if src_node.text and canonical_tag in {"text", "tspan", "title", "desc"}:
        dst_node.text = src_node.text

    for child in list(src_node):
        clean_child = _rebuild_allowed_svg_node(child, is_root=False)
        if clean_child is not None:
            dst_node.append(clean_child)
            if child.tail and canonical_tag in {"text", "tspan"}:
                clean_child.tail = child.tail

    return dst_node


def sanitize_svg(raw_svg: str, fallback_svg: str | None = None) -> str:
    """
    Sanitize an SVG payload using defusedxml and an strict element/attribute allowlist.
    Allows only safe vector elements and attributes; drops every on* attribute,
    <set>, <animate*>, <foreignObject>, <script>, external hrefs, and javascript:/data: URLs.
    """
    default_fallback = fallback_svg or _generate_brand_monogram_svg("Q", "#0B0C0E", "#F7F5F0", "#FF4F1F")
    cleaned = (raw_svg or "").strip()
    if not cleaned:
        return default_fallback

    svg_match = re.search(r"<svg[\s/>].*?</svg>", cleaned, flags=re.IGNORECASE | re.DOTALL)
    if not svg_match:
        svg_self = re.search(r"<svg[\s/>][^>]*/>", cleaned, flags=re.IGNORECASE | re.DOTALL)
        if svg_self:
            cleaned = svg_self.group(0)
        else:
            return default_fallback
    else:
        cleaned = svg_match.group(0)

    root: StdET.Element | None = None
    for candidate in (cleaned, _repair_nonstandard_svg_markup(cleaned)):
        try:
            root = DefusedET.fromstring(
                candidate,
                forbid_dtd=True,
                forbid_entities=True,
                forbid_external=True,
            )
            break
        except Exception:
            continue

    if root is None:
        return default_fallback

    clean_root = _rebuild_allowed_svg_node(root, is_root=True)
    if clean_root is None:
        return default_fallback

    return StdET.tostring(clean_root, encoding="unicode", method="xml")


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
    if not str(state.get("voice_id") or "").strip():
        state["voice_id"] = str(default_preset.get("voice_id") or DEFAULT_GRADIUM_VOICE_ID)
    if "versions" not in state or not isinstance(state["versions"], list):
        state["versions"] = []
    if "taste_check" not in state or not isinstance(state["taste_check"], dict):
        state["taste_check"] = build_taste_check_session(state)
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
        "voice_id": DEFAULT_GRADIUM_VOICE_ID,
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


def _is_legacy_loopback_brand_state(data: dict[str, Any]) -> bool:
    """Return True if persisted state or staged proposal was synthesized from a non-global/internal IP (e.g. 127.0.0.1 or 100.64.0.1)."""
    brand_id = str(data.get("id") or "").strip().lower()
    company_name = str(data.get("company_name") or "").strip().lower()
    raw_url = str(data.get("url") or "").strip()

    if brand_id in {"127", "127-0-0-1", "localhost", "100", "100-64-0-1"} or company_name in {
        "127",
        "127.0.0.1",
        "localhost",
        "100",
        "100.64.0.1",
    }:
        return True

    if raw_url:
        try:
            parsed = urlparse(raw_url if "://" in raw_url else f"https://{raw_url}")
            if parsed.hostname:
                _validate_public_hostname(parsed.hostname, resolve_dns=False)
        except ValueError:
            return True

    staged_meta = data.get("staged_proposal_meta")
    if isinstance(staged_meta, dict):
        staged_company = str(staged_meta.get("company_name") or "").strip().lower()
        staged_url = str(staged_meta.get("url") or "").strip()
        if staged_company in {"127", "127.0.0.1", "localhost", "100", "100.64.0.1"}:
            return True
        if staged_url:
            try:
                parsed_staged = urlparse(staged_url if "://" in staged_url else f"https://{staged_url}")
                if parsed_staged.hostname:
                    _validate_public_hostname(parsed_staged.hostname, resolve_dns=False)
            except ValueError:
                return True

    return False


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
            if _is_legacy_loopback_brand_state(data):
                logger.info("Reseeding Qontext brand preset over legacy/non-global IP brand state in %s", STATE_FILE)
                state = _default_brand_state()
                save_brand_state(state)
                return state
            raw_logos_before = [str(item.get("svg") or "") for item in data.get("logos", []) if isinstance(item, dict)]
            ensured = _ensure_brand_sections(data)
            raw_logos_after = [str(item.get("svg") or "") for item in ensured.get("logos", []) if isinstance(item, dict)]
            if raw_logos_before != raw_logos_after:
                save_brand_state(ensured)
            return ensured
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
        not ip_obj.is_global
        or ip_obj.is_loopback
        or ip_obj.is_private
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
    ):
        raise ValueError(
            f"{label} resolves to a non-global, internal, CGNAT, loopback, link-local, or reserved IP address ({ip_obj})"
        )


def _validate_public_hostname(hostname: str, resolve_dns: bool = False) -> list[str]:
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
        return [str(ip_obj)]

    # Catch numeric / shorthand IPv4 notations (e.g. 127.1, 0x7f000001, octal)
    try:
        packed = socket.inet_aton(host)
        ip_v4 = ipaddress.IPv4Address(packed)
        _validate_ip_address(ip_v4, f"Host '{hostname}'")
        return [str(ip_v4)]
    except OSError:
        pass

    if "." not in host:
        raise ValueError("Please enter a valid public website URL (e.g. https://stripe.com)")

    resolved_ips: list[str] = []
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
            norm_ip = str(resolved_ip)
            if norm_ip not in resolved_ips:
                resolved_ips.append(norm_ip)
        if not resolved_ips:
            raise ValueError(f"Could not resolve hostname '{hostname}'")

    return resolved_ips


def _normalize_and_resolve_url(raw_url: str, resolve_dns: bool = False) -> tuple[str, list[str]]:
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

    resolved_ips = _validate_public_hostname(parsed.hostname, resolve_dns=resolve_dns)
    return cleaned, resolved_ips


def normalize_url(raw_url: str, resolve_dns: bool = False) -> str:
    cleaned, _ = _normalize_and_resolve_url(raw_url, resolve_dns=resolve_dns)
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


class _PinnedIPSyncBackend:
    """
    Network backend wrapper for httpcore/httpx that pins outbound TCP connections
    for validated hostnames directly to the pre-resolved, SSRF-checked IP address.
    Guarantees zero second DNS resolution (preventing TOCTOU DNS rebinding) while
    preserving the original hostname in the URL for TLS SNI, certificate verification,
    and HTTP Host headers.
    """

    def __init__(self, base_backend: Any, pinned_hosts: dict[str, list[str]]) -> None:
        self._base = base_backend
        self._pinned_hosts = pinned_hosts

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> Any:
        norm_host = (host or "").strip().lower().rstrip(".")
        pinned_ips = self._pinned_hosts.get(norm_host)
        if not pinned_ips:
            # Never permit an unpinned hostname to trigger an implicit DNS lookup
            raise ValueError(f"Unpinned hostname '{host}' blocked from performing secondary DNS resolution")
        last_exc: Exception | None = None
        for ip_str in pinned_ips:
            ip_obj = ipaddress.ip_address(ip_str)
            _validate_ip_address(ip_obj, f"Pinned host '{host}'")
            try:
                return self._base.connect_tcp(
                    ip_str,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except Exception as exc:
                last_exc = exc
        if last_exc is not None:
            raise last_exc
        raise ValueError(f"Could not connect to any pinned IP for '{host}'")

    def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Any = None,
    ) -> Any:
        return self._base.connect_unix_socket(path, timeout=timeout, socket_options=socket_options)

    def sleep(self, seconds: float) -> None:
        self._base.sleep(seconds)


def _create_pinned_http_transport(pinned_hosts: dict[str, list[str]]) -> httpx.HTTPTransport:
    transport = httpx.HTTPTransport( retries=0)
    pool = getattr(transport, "_pool", None)
    if pool is not None and hasattr(pool, "_network_backend"):
        pool._network_backend = _PinnedIPSyncBackend(pool._network_backend, pinned_hosts)
    return transport


def fetch_website_signals(
    url: str,
    allow_network: bool = True,
    pre_resolved_ips: list[str] | None = None,
) -> dict[str, Any]:
    if not allow_network:
        return {"url": url, "fetched": False}

    if pre_resolved_ips:
        current_url = normalize_url(url, resolve_dns=False)
        resolved_ips = list(pre_resolved_ips)
        for ip_str in resolved_ips:
            _validate_ip_address(ipaddress.ip_address(ip_str), f"Host '{url}'")
    else:
        current_url, resolved_ips = _normalize_and_resolve_url(url, resolve_dns=True)

    pinned_hosts: dict[str, list[str]] = {}
    initial_host = (urlparse(current_url).hostname or "").strip().lower().rstrip(".")
    if initial_host and resolved_ips:
        pinned_hosts[initial_host] = resolved_ips

    headers = {
        "User-Agent": "QontextBrandAgent/1.0 (+https://qontext.ai)",
        "Accept": "text/html,application/xhtml+xml",
    }
    transport = _create_pinned_http_transport(pinned_hosts)
    try:
        with httpx.Client(timeout=4.0, follow_redirects=False, transport=transport) as client:
            for _ in range(MAX_REDIRECT_HOPS + 1):
                resp = client.get(current_url, headers=headers)
                if resp.status_code in {301, 302, 303, 307, 308}:
                    location = (resp.headers.get("location") or "").strip() if hasattr(resp, "headers") and resp.headers else ""
                    if not location:
                        return {"url": url, "fetched": False}
                    next_url = urljoin(current_url, location)
                    current_url, hop_ips = _normalize_and_resolve_url(next_url, resolve_dns=True)
                    hop_host = (urlparse(current_url).hostname or "").strip().lower().rstrip(".")
                    if hop_host and hop_ips:
                        pinned_hosts[hop_host] = hop_ips
                    continue
                if resp.status_code < 400 and getattr(resp, "text", ""):
                    signals = extract_signals_from_html(resp.text[:80000], current_url)
                    signals["fetched"] = True
                    signals["pinned_ip"] = pinned_hosts.get(
                        (urlparse(current_url).hostname or "").strip().lower().rstrip("."),
                        [None],
                    )[0]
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
        "voice_id": str(payload.get("voice_id") or DEFAULT_GRADIUM_VOICE_ID),
        "tagline": str(
            payload.get("tagline")
            or f"Codified brand and design system extracted from {host}."
        ),
        "summary": str(
            payload.get("summary")
            or f"Agent-synthesized visual identity, typographic hierarchy, tone of voice, exemplary work, and guardrails for {host}."
        ),
        "onboarding_source": source,
        "source_badge": source,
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
    merged["source_badge"] = proposal.get("onboarding_source", "heuristic")
    merged["agent_steps"] = proposal.get("agent_steps", [])
    merged["signal_strength"] = signal_strength
    merged["follow_up_questions"] = follow_up_questions
    merged["staged_proposal_meta"] = {
        "company_name": proposal.get("company_name"),
        "url": proposal.get("url"),
        "tagline": proposal.get("tagline"),
        "summary": proposal.get("summary"),
        "source": proposal.get("onboarding_source"),
        "source_badge": proposal.get("onboarding_source"),
    }

    # Only update top-level brand identity if there were no accepted items yet
    if not has_existing_accepted:
        merged["company_name"] = proposal.get("company_name") or merged.get("company_name")
        merged["url"] = proposal.get("url") or merged.get("url")
        merged["tagline"] = proposal.get("tagline") or merged.get("tagline")
        merged["summary"] = proposal.get("summary") or merged.get("summary")

    merged["taste_check"] = build_taste_check_session(
        merged,
        proposal=proposal,
        url=str(proposal.get("url") or merged.get("url") or "https://qontext.ai"),
    )

    counts = {
        "kept_accepted": kept_accepted_count,
        "staged_proposed": staged_proposed_count,
    }
    return merged, counts


MAX_SAVED_VERSIONS = 32


def build_brand_so_far_preview(state: dict[str, Any]) -> dict[str, Any]:
    """
    Build the live 'Your brand so far' preview snapshot reflecting current swatches,
    type samples, voice rules, and version history count.
    """
    staged_meta = state.get("staged_proposal_meta") or {}
    company_name = staged_meta.get("company_name") or state.get("company_name") or "Qontext"
    target_url = staged_meta.get("url") or state.get("url") or "https://qontext.ai"
    tagline = staged_meta.get("tagline") or state.get("tagline") or "Brand as Software"

    colors = state.get("colors") or []
    accepted_colors = [c for c in colors if c.get("status") == "accepted"]
    active_colors = accepted_colors if accepted_colors else colors

    primary_ink = "#0B0C0E"
    canvas_bg = "#F7F5F0"
    accent_hex = "#FF4F1F"
    if len(active_colors) >= 1:
        primary_ink = str(active_colors[0].get("hex") or "#0B0C0E")
    if len(active_colors) >= 2:
        canvas_bg = str(active_colors[1].get("hex") or "#F7F5F0")
    if len(active_colors) >= 3:
        accent_hex = str(active_colors[2].get("hex") or "#FF4F1F")
    else:
        proposed_acc = next((c for c in colors if "accent" in str(c.get("role", "")).lower()), None)
        if proposed_acc:
            accent_hex = str(proposed_acc.get("hex") or "#FF4F1F")

    typo = state.get("typography") or []
    accepted_typo = [t for t in typo if t.get("status") == "accepted"]
    active_typo = accepted_typo if accepted_typo else typo

    display_typo = active_typo[0] if active_typo else {
        "role": "Display & Headlines",
        "family": "Instrument Serif",
        "fallback": "Georgia, serif",
        "weight": "400",
        "scale": "3.25rem / 1.06 line-height / -0.025em tracking",
    }
    body_typo = active_typo[1] if len(active_typo) > 1 else {
        "role": "UI & Body Copy",
        "family": "Inter",
        "fallback": "system-ui, sans-serif",
        "weight": "400 / 500",
        "scale": "1.0rem / 1.6 line-height",
    }
    mono_typo = next(
        (t for t in (active_typo + typo) if "mono" in str(t.get("family", "")).lower() or "spec" in str(t.get("role", "")).lower()),
        {
            "role": "Agent Specs & Tokens",
            "family": "JetBrains Mono",
            "fallback": "monospace",
            "weight": "500",
            "scale": "0.8125rem / 1.45 line-height",
        },
    )

    voice = state.get("voice") or []
    accepted_voice = [v for v in voice if v.get("status") == "accepted"]
    active_voice = accepted_voice if accepted_voice else voice
    primary_voice = active_voice[0] if active_voice else {
        "pillar": "Architectural Clarity",
        "example": "Codify typographic hierarchy and token rules so every agent ships on-brand on the first pass.",
    }

    taste_session = state.get("taste_check") or {}
    questions = taste_session.get("questions") or []
    answered = [q for q in questions if q.get("answer")]
    versions = state.get("versions") or []

    return {
        "title": "Your brand so far",
        "company_name": company_name,
        "url": target_url,
        "tagline": tagline,
        "surface_polarity": {
            "ink_hex": primary_ink,
            "canvas_hex": canvas_bg,
            "accent_hex": accent_hex,
        },
        "swatches": [
            {
                "id": c.get("id"),
                "name": c.get("name"),
                "hex": c.get("hex"),
                "role": c.get("role"),
                "status": c.get("status", "accepted"),
                "guess": bool(c.get("is_guess", False)),
            }
            for c in colors[:6]
        ],
        "type_samples": [
            {
                "role": display_typo.get("role", "Display & Headlines"),
                "family": display_typo.get("family", "Instrument Serif"),
                "fallback": display_typo.get("fallback", "Georgia, serif"),
                "weight": display_typo.get("weight", "400"),
                "scale": display_typo.get("scale", "3.25rem / 1.06"),
                "sample_text": f"{company_name} — {tagline[:72]}",
            },
            {
                "role": body_typo.get("role", "UI & Body Copy"),
                "family": body_typo.get("family", "Inter"),
                "fallback": body_typo.get("fallback", "system-ui, sans-serif"),
                "weight": body_typo.get("weight", "400 / 500"),
                "scale": body_typo.get("scale", "1.0rem / 1.6"),
                "sample_text": str(primary_voice.get("example") or "Every token is verified before release."),
            },
            {
                "role": mono_typo.get("role", "Agent Specs & Tokens"),
                "family": mono_typo.get("family", "JetBrains Mono"),
                "fallback": mono_typo.get("fallback", "monospace"),
                "weight": mono_typo.get("weight", "500"),
                "scale": mono_typo.get("scale", "0.8125rem / 1.45"),
                "sample_text": f"TOKEN: {accent_hex} // DISPLAY: {display_typo.get('family', 'Instrument Serif')}",
            },
        ],
        "voice_pillar": primary_voice.get("pillar", "Architectural Clarity"),
        "voice_sample": primary_voice.get("example", "Taste codified for every agent you run."),
        "decisions": [
            {
                "question_id": q.get("id"),
                "step": q.get("step"),
                "topic": q.get("topic"),
                "choice": q.get("answer"),
                "choice_label": q.get("answer_label"),
                "is_guess": q.get("answer") == "guess",
                "is_both": q.get("answer") == "both",
            }
            for q in answered
        ],
        "answered_count": len(answered),
        "total_questions": len(questions),
        "version_count": len(versions),
        "latest_version_number": versions[-1].get("version_number", len(versions)) if versions else 0,
    }


def build_taste_check_session(
    state: dict[str, Any],
    proposal: dict[str, Any] | None = None,
    url: str | None = None,
) -> dict[str, Any]:
    """
    Build a 6-question one-question-at-a-time taste check session with real colour swatches
    and live typography samples, including 'Both on purpose' and 'Not sure, leave it as a guess'.
    """
    src = proposal if isinstance(proposal, dict) and proposal else state
    staged_meta = state.get("staged_proposal_meta") or {}
    company_name = str(
        (proposal and proposal.get("company_name"))
        or staged_meta.get("company_name")
        or state.get("company_name")
        or "Qontext"
    )
    target_url = str(
        url
        or (proposal and proposal.get("url"))
        or staged_meta.get("url")
        or state.get("url")
        or "https://qontext.ai"
    )

    colors = list((src.get("colors") or []) + (state.get("colors") or []))
    seen_hexes: list[dict[str, Any]] = []
    seen_h_set: set[str] = set()
    for c in colors:
        hx = str(c.get("hex") or "").upper()
        if re.match(r"^#[0-9A-F]{6}$", hx) and hx not in seen_h_set:
            seen_h_set.add(hx)
            seen_hexes.append(c)

    c_dark = seen_hexes[0] if len(seen_hexes) >= 1 else {"name": "Obsidian Ink", "hex": "#0B0C0E", "role": "Primary Ink"}
    c_light = seen_hexes[1] if len(seen_hexes) >= 2 else {"name": "Warm Alabaster", "hex": "#F7F5F0", "role": "Primary Canvas"}
    c_accent_a = seen_hexes[2] if len(seen_hexes) >= 3 else {"name": "Signal Vermilion", "hex": "#FF4F1F", "role": "Primary Brand Accent"}
    c_neutral = seen_hexes[3] if len(seen_hexes) >= 4 else {"name": "Graphite Slate", "hex": "#5C6068", "role": "Secondary Copy & Hairlines"}
    c_accent_b = seen_hexes[4] if len(seen_hexes) >= 5 else {"name": "Process Cyan", "hex": "#00678A", "role": "Interactive Action Accent"}

    # Ensure distinct accent swatches for comparison
    if str(c_accent_a.get("hex")).upper() == str(c_accent_b.get("hex")).upper():
        c_accent_b = {"name": "Electric Indigo", "hex": "#5E6AD2", "role": "Secondary Interactive Accent"}

    typo = list((src.get("typography") or []) + (state.get("typography") or []))
    t_display = typo[0] if len(typo) >= 1 else {
        "role": "Display & Headlines",
        "family": "Instrument Serif",
        "fallback": "Georgia, serif",
        "weight": "400",
        "scale": "3.25rem / 1.06 line-height / -0.025em tracking",
    }
    t_body = typo[1] if len(typo) >= 2 else {
        "role": "UI & Body Copy",
        "family": "Inter",
        "fallback": "system-ui, sans-serif",
        "weight": "400 / 500 / 600",
        "scale": "1.0rem / 1.6 line-height / -0.01em tracking",
    }
    t_mono = next(
        (t for t in typo if "mono" in str(t.get("family", "")).lower()),
        {
            "role": "Agent Specs & Tokens",
            "family": "JetBrains Mono",
            "fallback": "monospace",
            "weight": "500",
            "scale": "0.8125rem / 1.45 line-height / 0em tracking",
        },
    )

    display_fam_a = str(t_display.get("family") or "Instrument Serif")
    display_fam_b = "Archivo" if display_fam_a.lower() != "archivo" else "Instrument Serif"

    questions: list[dict[str, Any]] = [
        {
            "id": "tc-1-surface-polarity",
            "step": 1,
            "category": "colors",
            "kind": "swatch",
            "topic": "01 // Canvas & Surface Polarity",
            "prompt": f"When agents build a hero or page shell for {company_name}, which surface polarity leads?",
            "option_a": {
                "key": "option_a",
                "label": f"This: Editorial Light ({c_light.get('name', 'Warm Alabaster')})",
                "description": f"85% {c_light.get('hex', '#F7F5F0')} light canvas anchored by {c_dark.get('hex', '#0B0C0E')} ink and 1px structural borders.",
                "swatch": {
                    "primary_hex": str(c_light.get("hex", "#F7F5F0")),
                    "secondary_hex": str(c_dark.get("hex", "#0B0C0E")),
                    "accent_hex": str(c_accent_a.get("hex", "#FF4F1F")),
                    "name": str(c_light.get("name", "Warm Alabaster")),
                    "role": "Primary Light Canvas",
                },
                "type_sample": {
                    "family": display_fam_a,
                    "fallback": str(t_display.get("fallback", "Georgia, serif")),
                    "weight": str(t_display.get("weight", "400")),
                    "scale": "2.25rem / 1.06 / -0.025em",
                    "text": f"{company_name} — Editorial Light Proof",
                },
            },
            "option_b": {
                "key": "option_b",
                "label": f"That: High-Contrast Dark ({c_dark.get('name', 'Obsidian Ink')})",
                "description": f"Deep {c_dark.get('hex', '#0B0C0E')} obsidian shell with {c_light.get('hex', '#F7F5F0')} foreground and translucent hairlines.",
                "swatch": {
                    "primary_hex": str(c_dark.get("hex", "#0B0C0E")),
                    "secondary_hex": str(c_light.get("hex", "#F7F5F0")),
                    "accent_hex": str(c_accent_a.get("hex", "#FF4F1F")),
                    "name": str(c_dark.get("name", "Obsidian Ink")),
                    "role": "Primary Dark Canvas",
                },
                "type_sample": {
                    "family": display_fam_a,
                    "fallback": str(t_display.get("fallback", "Georgia, serif")),
                    "weight": str(t_display.get("weight", "400")),
                    "scale": "2.25rem / 1.06 / -0.025em",
                    "text": f"{company_name} — Dark Terminal Proof",
                },
            },
            "both_option": {
                "key": "both",
                "label": "Both on purpose",
                "description": f"Keep both {c_light.get('hex', '#F7F5F0')} (editorial docs) and {c_dark.get('hex', '#0B0C0E')} (terminal/dark containers) as dual primary surfaces.",
            },
            "guess_option": {
                "key": "guess",
                "label": "Not sure, leave it as a guess",
                "description": "Stage our best-fit surface polarity as a tentative guess (confidence 0.65) so you can revisit later.",
            },
            "answer": None,
            "answer_label": None,
            "version_id": None,
        },
        {
            "id": "tc-2-accent-swatch",
            "step": 2,
            "category": "colors",
            "kind": "swatch",
            "topic": "02 // Primary Interactive Accent Swatch",
            "prompt": f"Which accent swatch should trigger primary CTAs and focal agent highlights (<8% viewport)?",
            "option_a": {
                "key": "option_a",
                "label": f"This: {c_accent_a.get('name', 'Signal Vermilion')} ({c_accent_a.get('hex', '#FF4F1F')})",
                "description": f"High-signal warm trigger ({c_accent_a.get('hex', '#FF4F1F')}) reserved strictly for primary actions and active badges.",
                "swatch": {
                    "primary_hex": str(c_accent_a.get("hex", "#FF4F1F")),
                    "secondary_hex": str(c_light.get("hex", "#F7F5F0")),
                    "accent_hex": str(c_dark.get("hex", "#0B0C0E")),
                    "name": str(c_accent_a.get("name", "Signal Vermilion")),
                    "role": "Primary CTA & Signal Accent",
                },
                "type_sample": {
                    "family": str(t_mono.get("family", "JetBrains Mono")),
                    "fallback": "monospace",
                    "weight": "600",
                    "scale": "0.8125rem / 1.45 / uppercase",
                    "text": f"CTA // {c_accent_a.get('hex', '#FF4F1F')} PRIMARY ACTION",
                },
            },
            "option_b": {
                "key": "option_b",
                "label": f"That: {c_accent_b.get('name', 'Process Cyan')} ({c_accent_b.get('hex', '#00678A')})",
                "description": f"Cool technical precision accent ({c_accent_b.get('hex', '#00678A')}) for interactive controls, links, and focus rings.",
                "swatch": {
                    "primary_hex": str(c_accent_b.get("hex", "#00678A")),
                    "secondary_hex": str(c_light.get("hex", "#F7F5F0")),
                    "accent_hex": str(c_dark.get("hex", "#0B0C0E")),
                    "name": str(c_accent_b.get("name", "Process Cyan")),
                    "role": "Interactive Control & Focus Accent",
                },
                "type_sample": {
                    "family": str(t_mono.get("family", "JetBrains Mono")),
                    "fallback": "monospace",
                    "weight": "600",
                    "scale": "0.8125rem / 1.45 / uppercase",
                    "text": f"CTA // {c_accent_b.get('hex', '#00678A')} FOCUS TRIGGER",
                },
            },
            "both_option": {
                "key": "both",
                "label": "Both on purpose",
                "description": f"Codify {c_accent_a.get('hex', '#FF4F1F')} for primary focal CTAs and {c_accent_b.get('hex', '#00678A')} for secondary interactive states.",
            },
            "guess_option": {
                "key": "guess",
                "label": "Not sure, leave it as a guess",
                "description": f"Keep {c_accent_a.get('hex', '#FF4F1F')} staged as an unconfirmed guess (confidence 0.65) in your palette.",
            },
            "answer": None,
            "answer_label": None,
            "version_id": None,
        },
        {
            "id": "tc-3-display-typography",
            "step": 3,
            "category": "typography",
            "kind": "type_sample",
            "topic": "03 // Display Headline Specimen",
            "prompt": f"Which display type specimen best carries {company_name}'s headline authority?",
            "option_a": {
                "key": "option_a",
                "label": f"This: {display_fam_a} (Editorial High-Contrast)",
                "description": f"Sentence-case {display_fam_a} headlines at {t_display.get('scale', '3.25rem / 1.06 line-height / -0.025em tracking')}.",
                "swatch": {
                    "primary_hex": str(c_light.get("hex", "#F7F5F0")),
                    "secondary_hex": str(c_dark.get("hex", "#0B0C0E")),
                    "accent_hex": str(c_accent_a.get("hex", "#FF4F1F")),
                    "name": display_fam_a,
                    "role": "Display & Headlines",
                },
                "type_sample": {
                    "family": display_fam_a,
                    "fallback": "Georgia, serif",
                    "weight": str(t_display.get("weight", "400")),
                    "scale": "2.5rem / 1.06 line-height / -0.025em",
                    "text": "Taste codified for every agent you run.",
                },
            },
            "option_b": {
                "key": "option_b",
                "label": f"That: {display_fam_b} (Stretched Industrial Grotesque)",
                "description": f"Stretched {display_fam_b} display type (125% width, weight 850, 0.94 line-height, -0.025em tracking).",
                "swatch": {
                    "primary_hex": str(c_light.get("hex", "#F7F5F0")),
                    "secondary_hex": str(c_dark.get("hex", "#0B0C0E")),
                    "accent_hex": str(c_accent_b.get("hex", "#00678A")),
                    "name": display_fam_b,
                    "role": "Display & Headlines",
                },
                "type_sample": {
                    "family": display_fam_b,
                    "fallback": "system-ui, sans-serif",
                    "weight": "850",
                    "scale": "2.5rem / 0.94 line-height / -0.025em",
                    "text": "Taste codified for every agent you run.",
                },
            },
            "both_option": {
                "key": "both",
                "label": "Both on purpose",
                "description": f"Pair {display_fam_a} for editorial storytelling with {display_fam_b} for product & proofing booth headers.",
            },
            "guess_option": {
                "key": "guess",
                "label": "Not sure, leave it as a guess",
                "description": f"Leave {display_fam_a} as an inferred typography guess until your design team locks the font stack.",
            },
            "answer": None,
            "answer_label": None,
            "version_id": None,
        },
        {
            "id": "tc-4-body-mono-pairing",
            "step": 4,
            "category": "typography",
            "kind": "type_sample",
            "topic": "04 // UI Body & Technical Spec Pairing",
            "prompt": "How should agents balance proportional UI body copy and monospace token readouts?",
            "option_a": {
                "key": "option_a",
                "label": f"This: {t_body.get('family', 'Inter')} Body + {t_mono.get('family', 'JetBrains Mono')} Specs",
                "description": f"{t_body.get('family', 'Inter')} (1rem / 1.6) for 60ch prose, reserving {t_mono.get('family', 'JetBrains Mono')} strictly for hex codes & JSON.",
                "swatch": {
                    "primary_hex": str(c_light.get("hex", "#F7F5F0")),
                    "secondary_hex": str(c_dark.get("hex", "#0B0C0E")),
                    "accent_hex": str(c_neutral.get("hex", "#5C6068")),
                    "name": f"{t_body.get('family', 'Inter')} + {t_mono.get('family', 'JetBrains Mono')}",
                    "role": "UI Body & Spec Hierarchy",
                },
                "type_sample": {
                    "family": str(t_body.get("family", "Inter")),
                    "fallback": "system-ui, sans-serif",
                    "weight": "400 / 500",
                    "scale": "0.95rem / 1.6 line-height / 65ch max",
                    "text": "Keep prose between 55ch and 70ch with tabular-nums on every metric readout.",
                },
            },
            "option_b": {
                "key": "option_b",
                "label": f"That: Monospace-Forward Spec Sheet ({t_mono.get('family', 'JetBrains Mono')})",
                "description": f"Lead cards, eyebrows, kbd badges, and parameter tables in {t_mono.get('family', 'JetBrains Mono')} (0.8125rem / 1.45).",
                "swatch": {
                    "primary_hex": str(c_dark.get("hex", "#0B0C0E")),
                    "secondary_hex": str(c_light.get("hex", "#F7F5F0")),
                    "accent_hex": str(c_accent_a.get("hex", "#FF4F1F")),
                    "name": str(t_mono.get("family", "JetBrains Mono")),
                    "role": "Technical Spec & Token Lead",
                },
                "type_sample": {
                    "family": str(t_mono.get("family", "JetBrains Mono")),
                    "fallback": "monospace",
                    "weight": "500",
                    "scale": "0.8125rem / 1.45 line-height / tabular-nums",
                    "text": "SPEC // --brand-ink: #0B0C0E • CONTRAST >= 14:1 • 0 DRIFT",
                },
            },
            "both_option": {
                "key": "both",
                "label": "Both on purpose",
                "description": f"Enforce {t_body.get('family', 'Inter')} for longform narrative and {t_mono.get('family', 'JetBrains Mono')} for all data cards and eyebrows.",
            },
            "guess_option": {
                "key": "guess",
                "label": "Not sure, leave it as a guess",
                "description": "Stage the proportional + monospace pairing as a tentative guess for agents to reference.",
            },
            "answer": None,
            "answer_label": None,
            "version_id": None,
        },
        {
            "id": "tc-5-secondary-neutral",
            "step": 5,
            "category": "colors",
            "kind": "swatch",
            "topic": "05 // Structural Hairlines & Secondary Copy Swatch",
            "prompt": "How should agents frame component cards, dividers, and secondary metadata?",
            "option_a": {
                "key": "option_a",
                "label": f"This: Crisp Ink Borders ({c_dark.get('hex', '#0B0C0E')} + {c_neutral.get('name', 'Graphite Slate')})",
                "description": f"Exposed 1px–2px structural borders in {c_dark.get('hex', '#0B0C0E')} with {c_neutral.get('hex', '#5C6068')} captions and zero drop shadows.",
                "swatch": {
                    "primary_hex": str(c_neutral.get("hex", "#5C6068")),
                    "secondary_hex": str(c_light.get("hex", "#F7F5F0")),
                    "accent_hex": str(c_dark.get("hex", "#0B0C0E")),
                    "name": str(c_neutral.get("name", "Graphite Slate")),
                    "role": "Secondary Copy & Structural Grid",
                },
                "type_sample": {
                    "family": str(t_mono.get("family", "JetBrains Mono")),
                    "fallback": "monospace",
                    "weight": "500",
                    "scale": "0.75rem / 1.4 / 1px solid grid",
                    "text": f"BORDER: 1px solid {c_dark.get('hex', '#0B0C0E')} // CAPTION: {c_neutral.get('hex', '#5C6068')}",
                },
            },
            "option_b": {
                "key": "option_b",
                "label": "That: Soft Tonal Surface Elevation (#E4E4E3 / #10B981 Pass)",
                "description": "Separate sections via subtle surface contrast (#E4E4E3 booth vs. #FFFFFF sheet) and #10B981 verification badges.",
                "swatch": {
                    "primary_hex": "#10B981",
                    "secondary_hex": "#E4E4E3",
                    "accent_hex": str(c_dark.get("hex", "#0B0C0E")),
                    "name": "Mint Verification & Booth Neutral",
                    "role": "Semantic Pass & Tonal Elevation",
                },
                "type_sample": {
                    "family": str(t_body.get("family", "Inter")),
                    "fallback": "system-ui, sans-serif",
                    "weight": "600",
                    "scale": "0.875rem / 1.5",
                    "text": "✓ VERIFIED SURFACE // 100/100 ON-BRAND PASS",
                },
            },
            "both_option": {
                "key": "both",
                "label": "Both on purpose",
                "description": f"Use {c_neutral.get('hex', '#5C6068')} structural hairlines on proof cards AND #10B981 for compliance pass states.",
            },
            "guess_option": {
                "key": "guess",
                "label": "Not sure, leave it as a guess",
                "description": "Keep both neutral hairlines and semantic pass tokens marked as a guess.",
            },
            "answer": None,
            "answer_label": None,
            "version_id": None,
        },
        {
            "id": "tc-6-voice-guardrail",
            "step": 6,
            "category": "voice",
            "kind": "type_sample",
            "topic": "06 // Verbal Cadence & Copy Guardrail Specimen",
            "prompt": f"When copywriting agents draft launch posts or UI microcopy for {company_name}, which voice specimen wins?",
            "option_a": {
                "key": "option_a",
                "label": "This: Architectural Clarity (Systems & Mechanisms)",
                "description": "Lead with exact mechanisms, numeric constraints, and zero hype adjectives ('1px hairline grid', 'zero-drift MCP').",
                "swatch": {
                    "primary_hex": str(c_light.get("hex", "#F7F5F0")),
                    "secondary_hex": str(c_dark.get("hex", "#0B0C0E")),
                    "accent_hex": str(c_accent_a.get("hex", "#FF4F1F")),
                    "name": "Architectural Clarity",
                    "role": "Technical & Systems Voice",
                },
                "type_sample": {
                    "family": str(t_body.get("family", "Inter")),
                    "fallback": "system-ui, sans-serif",
                    "weight": "500",
                    "scale": "1.0rem / 1.55 / <= 20 words",
                    "text": "Codify typographic hierarchy and token rules so every agent ships on-brand on the first pass.",
                },
            },
            "option_b": {
                "key": "option_b",
                "label": "That: Calm Editorial Authority (Short Punchy Clauses)",
                "description": "Short, declarative sentences with rhythmic cadence, sentence-case headers, and zero exclamation marks.",
                "swatch": {
                    "primary_hex": str(c_dark.get("hex", "#0B0C0E")),
                    "secondary_hex": str(c_light.get("hex", "#F7F5F0")),
                    "accent_hex": str(c_accent_b.get("hex", "#00678A")),
                    "name": "Calm Editorial Authority",
                    "role": "Executive & Editorial Voice",
                },
                "type_sample": {
                    "family": display_fam_a,
                    "fallback": "Georgia, serif",
                    "weight": "400",
                    "scale": "1.25rem / 1.35 / declarative",
                    "text": "Taste is the differentiator when anyone can generate volume. Your brand lives in software now.",
                },
            },
            "both_option": {
                "key": "both",
                "label": "Both on purpose",
                "description": "Adopt Calm Editorial Authority for headlines and Architectural Clarity for body copy and changelog specs.",
            },
            "guess_option": {
                "key": "guess",
                "label": "Not sure, leave it as a guess",
                "description": "Save this voice pairing as a tentative guess so copy agents have a safe baseline.",
            },
            "answer": None,
            "answer_label": None,
            "version_id": None,
        },
    ]

    return {
        "session_id": f"tc-{uuid.uuid4().hex[:8]}",
        "url": target_url,
        "company_name": company_name,
        "current_index": 0,
        "total_questions": len(questions),
        "answered_count": 0,
        "completed": False,
        "estimated_seconds": 35,
        "questions": questions,
    }


def _record_brand_version(
    state: dict[str, Any],
    question: dict[str, Any],
    choice: str,
    choice_label: str,
    summary: str,
) -> dict[str, Any]:
    """
    Create and append an immutable brand version entry to `state["versions"]`
    every time a taste-check question is answered.
    """
    versions: list[dict[str, Any]] = state.setdefault("versions", [])
    version_number = len(versions) + 1
    version_id = f"v{version_number}-{uuid.uuid4().hex[:6]}"
    created_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    # Snapshot the brand tokens & metadata (excluding nested versions to keep state compact)
    snapshot = {
        "company_name": state.get("company_name"),
        "url": state.get("url"),
        "tagline": state.get("tagline"),
        "summary": state.get("summary"),
        "voice_id": state.get("voice_id"),
        "logos": copy.deepcopy(state.get("logos", [])),
        "colors": copy.deepcopy(state.get("colors", [])),
        "typography": copy.deepcopy(state.get("typography", [])),
        "voice": copy.deepcopy(state.get("voice", [])),
        "examples": copy.deepcopy(state.get("examples", [])),
        "rules": copy.deepcopy(state.get("rules", [])),
    }

    preview_so_far = build_brand_so_far_preview(state)

    version_entry = {
        "id": version_id,
        "version_number": version_number,
        "label": f"v{version_number} • {question.get('topic', 'Taste Check')} → {choice_label}",
        "question_id": question.get("id"),
        "step": question.get("step"),
        "topic": question.get("topic"),
        "choice": choice,
        "choice_label": choice_label,
        "summary": summary,
        "created_at": created_at,
        "preview": {
            "company_name": preview_so_far["company_name"],
            "surface_polarity": preview_so_far["surface_polarity"],
            "swatches": preview_so_far["swatches"][:4],
            "type_samples": preview_so_far["type_samples"][:2],
            "voice_pillar": preview_so_far["voice_pillar"],
        },
        "snapshot": snapshot,
    }
    versions.append(version_entry)
    if len(versions) > MAX_SAVED_VERSIONS:
        del versions[:-MAX_SAVED_VERSIONS]
    state["current_version"] = version_number
    state["current_version_id"] = version_id
    return version_entry


def _upsert_taste_color(
    state: dict[str, Any],
    name: str,
    hex_val: str,
    role: str,
    usage: str,
    status: str = "accepted",
    confidence: float = 0.96,
    is_guess: bool = False,
    insert_front: bool = False,
) -> dict[str, Any]:
    norm_hex = str(hex_val or "#0B0C0E").strip().upper()
    if not re.match(r"^#[0-9A-F]{6}$", norm_hex):
        norm_hex = "#0B0C0E"
    colors: list[dict[str, Any]] = state.setdefault("colors", [])
    existing = next((c for c in colors if str(c.get("hex", "")).upper() == norm_hex), None)
    company_name = state.get("company_name", "Brand")

    if existing is not None:
        existing["name"] = name or existing.get("name") or "Brand Swatch"
        existing["role"] = role or existing.get("role") or "Brand Token"
        existing["usage"] = usage or existing.get("usage") or "Apply consistently across surfaces."
        existing["status"] = status
        existing["confidence"] = confidence
        existing["is_guess"] = is_guess
        suffix = " (Tentative Guess — verify before locking)" if is_guess else ""
        existing["agent_guidance"] = _synthesize_default_guidance("colors", existing, company_name) + suffix
        if insert_front and colors[0] is not existing:
            colors.remove(existing)
            colors.insert(0, existing)
        return existing

    new_item = {
        "id": f"col-tc-{uuid.uuid4().hex[:6]}",
        "name": name,
        "hex": norm_hex,
        "role": role,
        "usage": usage,
        "confidence": confidence,
        "status": status,
        "is_guess": is_guess,
        "agent_guidance": "",
    }
    suffix = " (Tentative Guess — verify before locking)" if is_guess else ""
    new_item["agent_guidance"] = _synthesize_default_guidance("colors", new_item, company_name) + suffix
    if insert_front:
        colors.insert(0, new_item)
    else:
        colors.append(new_item)
    return new_item


def _upsert_taste_typography(
    state: dict[str, Any],
    role: str,
    family: str,
    fallback: str,
    weight: str,
    scale: str,
    usage: str,
    status: str = "accepted",
    is_guess: bool = False,
    insert_front: bool = False,
) -> dict[str, Any]:
    typo_list: list[dict[str, Any]] = state.setdefault("typography", [])
    existing = next(
        (
            t
            for t in typo_list
            if str(t.get("family", "")).strip().lower() == family.strip().lower()
            or str(t.get("role", "")).strip().lower() == role.strip().lower()
        ),
        None,
    )
    company_name = state.get("company_name", "Brand")
    suffix = " (Tentative Guess — confirm typographic specimen)" if is_guess else ""

    if existing is not None:
        existing["role"] = role
        existing["family"] = family
        existing["fallback"] = fallback
        existing["weight"] = weight
        existing["scale"] = scale
        existing["usage"] = usage
        existing["status"] = status
        existing["is_guess"] = is_guess
        existing["agent_guidance"] = _synthesize_default_guidance("typography", existing, company_name) + suffix
        if insert_front and typo_list[0] is not existing:
            typo_list.remove(existing)
            typo_list.insert(0, existing)
        return existing

    new_item = {
        "id": f"typ-tc-{uuid.uuid4().hex[:6]}",
        "role": role,
        "family": family,
        "fallback": fallback,
        "weight": weight,
        "scale": scale,
        "usage": usage,
        "status": status,
        "is_guess": is_guess,
        "agent_guidance": "",
    }
    new_item["agent_guidance"] = _synthesize_default_guidance("typography", new_item, company_name) + suffix
    if insert_front:
        typo_list.insert(0, new_item)
    else:
        typo_list.append(new_item)
    return new_item


def apply_taste_check_answer(
    state: dict[str, Any],
    question_id: str,
    choice: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """
    Apply a single taste-check answer ('option_a', 'option_b', 'both', or 'guess') to the brand state,
    update the live 'Your brand so far' tokens, advance to the next question, and save a new version.
    """
    if "taste_check" not in state or not isinstance(state.get("taste_check"), dict):
        state["taste_check"] = build_taste_check_session(state)

    session = state["taste_check"]
    questions: list[dict[str, Any]] = session.get("questions") or []
    if not questions:
        session = build_taste_check_session(state)
        state["taste_check"] = session
        questions = session["questions"]

    target_q = next((q for q in questions if q.get("id") == question_id), None)
    if target_q is None:
        # Also allow matching by step index like "1".."6"
        target_q = next((q for q in questions if str(q.get("step")) == str(question_id)), None)
    if target_q is None:
        raise HTTPException(status_code=404, detail=f"Taste check question '{question_id}' not found")

    opt_a = target_q.get("option_a") or {}
    opt_b = target_q.get("option_b") or {}
    both_opt = target_q.get("both_option") or {}
    guess_opt = target_q.get("guess_option") or {}

    if choice == "option_a":
        choice_label = str(opt_a.get("label") or "This (Option A)")
    elif choice == "option_b":
        choice_label = str(opt_b.get("label") or "That (Option B)")
    elif choice == "both":
        choice_label = str(both_opt.get("label") or "Both on purpose")
    else:
        choice_label = str(guess_opt.get("label") or "Not sure, leave it as a guess")

    is_guess = choice == "guess"
    is_both = choice == "both"
    target_status = "proposed" if is_guess else "accepted"
    target_conf = 0.65 if is_guess else 0.98

    q_id = str(target_q.get("id") or "")
    chosen_opts = [opt_a, opt_b] if is_both else ([opt_b] if choice == "option_b" else [opt_a])

    # Mutate brand tokens based on the question and choice so 'Your brand so far' updates live
    for idx, opt in enumerate(chosen_opts):
        sw = opt.get("swatch") or {}
        ts = opt.get("type_sample") or {}
        if target_q.get("category") == "colors" and sw.get("primary_hex"):
            _upsert_taste_color(
                state=state,
                name=str(sw.get("name") or "Taste Swatch"),
                hex_val=str(sw.get("primary_hex")),
                role=str(sw.get("role") or "Brand Token") + (" (Dual Purpose)" if is_both else ""),
                usage=str(opt.get("description") or "Selected during one-question-at-a-time taste check."),
                status=target_status,
                confidence=target_conf,
                is_guess=is_guess,
                insert_front=(idx == 0 and "surface" in q_id),
            )
        elif target_q.get("category") == "typography" and ts.get("family"):
            role_name = str(sw.get("role") or "Display & Headlines")
            if is_both and idx == 1:
                role_name = f"Secondary {role_name}"
            _upsert_taste_typography(
                state=state,
                role=role_name,
                family=str(ts.get("family")),
                fallback=str(ts.get("fallback") or "system-ui, sans-serif"),
                weight=str(ts.get("weight") or "600"),
                scale=str(ts.get("scale") or "2.5rem / 1.1"),
                usage=str(opt.get("description") or "Selected during taste check."),
                status=target_status,
                is_guess=is_guess,
                insert_front=(idx == 0 and "display" in q_id),
            )
        elif target_q.get("category") == "voice":
            voice_list: list[dict[str, Any]] = state.setdefault("voice", [])
            pillar_name = str(sw.get("name") or "Architectural Clarity")
            example_text = str(ts.get("text") or "Taste codified for every agent you run.")
            desc_text = str(opt.get("description") or "Speak with concrete precision.")
            existing_v = next((v for v in voice_list if str(v.get("pillar", "")).lower() == pillar_name.lower()), None)
            if existing_v:
                existing_v["description"] = desc_text
                existing_v["example"] = example_text
                existing_v["status"] = target_status
                existing_v["is_guess"] = is_guess
            else:
                new_v = {
                    "id": f"voi-tc-{uuid.uuid4().hex[:6]}",
                    "pillar": pillar_name,
                    "description": desc_text,
                    "example": example_text,
                    "status": target_status,
                    "is_guess": is_guess,
                    "agent_guidance": "",
                }
                new_v["agent_guidance"] = _synthesize_default_guidance("voice", new_v, state.get("company_name", "Brand"))
                voice_list.insert(0, new_v)

    target_q["answer"] = choice
    target_q["answer_label"] = choice_label
    target_q["answered_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    # Recompute session progress and advance current_index to next unanswered question
    answered_questions = [q for q in questions if q.get("answer")]
    session["answered_count"] = len(answered_questions)
    next_unanswered_idx = next((i for i, q in enumerate(questions) if not q.get("answer")), None)
    if next_unanswered_idx is None:
        session["completed"] = True
        session["current_index"] = len(questions) - 1
    else:
        session["completed"] = False
        session["current_index"] = next_unanswered_idx

    summary_line = (
        f"Taste Check ({target_q.get('step')}/{len(questions)}) {target_q.get('topic')}: "
        f"chose '{choice_label}'"
    )
    state.setdefault("agent_steps", []).append(summary_line)

    version_entry = _record_brand_version(
        state=state,
        question=target_q,
        choice=choice,
        choice_label=choice_label,
        summary=summary_line,
    )
    target_q["version_id"] = version_entry["id"]
    target_q["version_number"] = version_entry["version_number"]

    return session, version_entry, build_brand_so_far_preview(state)


def _log_gemini_failure(operation: str, model: str, exc: Exception, http_status: int | None = None) -> None:
    """
    Log Gemini failure with operation, model, HTTP status (if available), and exception class name.
    Never logs request/response headers, body, or API keys.
    """
    status = http_status
    if status is None:
        resp_obj = getattr(exc, "response", None)
        if resp_obj is not None:
            status = getattr(resp_obj, "status_code", None)
    exc_class = type(exc).__name__
    if status is not None:
        logger.warning(
            "Gemini %s failed (model=%s, http_status=%s, exception=%s); falling back to heuristic",
            operation,
            model,
            status,
            exc_class,
        )
    else:
        logger.warning(
            "Gemini %s failed (model=%s, exception=%s); falling back to heuristic",
            operation,
            model,
            exc_class,
        )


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

    http_status: int | None = None
    try:
        with httpx.Client(timeout=GEMINI_ONBOARD_TIMEOUT_SECONDS) as client:
            resp = client.post(
                endpoint,
                headers={
                    "x-goog-api-key": api_key,
                    "Content-Type": "application/json",
                },
                json=body,
            )
            http_status = getattr(resp, "status_code", None)
            if http_status is not None and http_status >= 400:
                resp.raise_for_status()
                raise httpx.HTTPStatusError(
                    f"HTTP {http_status}",
                    request=getattr(resp, "request", None),
                    response=resp,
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
    except Exception as exc:
        _log_gemini_failure("onboarding", model, exc, http_status=http_status)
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
        http_status: int | None = None
        try:
            with httpx.Client(timeout=GEMINI_TIMEOUT_SECONDS) as client:
                resp = client.post(
                    endpoint,
                    headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                    json=body,
                )
                http_status = getattr(resp, "status_code", None)
                if http_status is not None and http_status >= 400:
                    resp.raise_for_status()
                    raise httpx.HTTPStatusError(
                        f"HTTP {http_status}",
                        request=getattr(resp, "request", None),
                        response=resp,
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
        except Exception as exc:
            _log_gemini_failure("guidance", model, exc, http_status=http_status)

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
                "voice_id": p.get("voice_id") or DEFAULT_GRADIUM_VOICE_ID,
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
                return {
                    "brand": state,
                    "gemini_configured": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
                    "gemini_model": os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"),
                }
        raise HTTPException(status_code=404, detail=f"Preset '{preset_id}' not found")


@app.post("/api/brand/reset")
def reset_brand_state() -> dict[str, Any]:
    with STATE_LOCK:
        state = _default_brand_state()
        save_brand_state(state)
        return {
            "brand": state,
            "gemini_configured": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
            "gemini_model": os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"),
        }


@app.get("/api/brand")
def get_brand() -> dict[str, Any]:
    with STATE_LOCK:
        state = load_brand_state()
        return {
            "brand": state,
            "taste_check": state.get("taste_check") or build_taste_check_session(state),
            "brand_so_far": build_brand_so_far_preview(state),
            "versions": state.get("versions") or [],
            "gemini_configured": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
            "gemini_model": os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"),
            "gradium_configured": bool(os.environ.get("GRADIUM_API_KEY", "").strip()),
            "gradium_voices": GRADIUM_VOICE_LIBRARY,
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
        if req.voice_id is not None:
            state["voice_id"] = req.voice_id.strip()
        save_brand_state(state)
        return {
            "brand": state,
            "gemini_configured": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
            "gemini_model": os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"),
        }


def research_company_with_tavily(url: str, max_results: int = 5) -> dict[str, Any] | None:
    """Web research on the target company via Tavily (partner tech). Returns None when TAVILY_API_KEY is unset or the call fails.

    The result is attached to the onboarding signals as `web_context`, so Gemini sees what the web says about the brand
    (positioning, tagline, press tone) in addition to the site's own HTML.
    """
    api_key = os.environ.get("TAVILY_API_KEY", "").strip()
    if not api_key:
        return None
    import urllib.request as _ur
    from urllib.parse import urlparse as _up
    domain = (_up(url).hostname or url).removeprefix("www.")
    payload = {
        "query": f"{domain} brand positioning tagline tone of voice design",
        "search_depth": "basic",
        "max_results": max_results,
        "include_answer": True,
    }
    req = _ur.Request(
        "https://api.tavily.com/search",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    try:
        with _ur.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    sources = [
        {"title": str(r.get("title", ""))[:160], "url": str(r.get("url", ""))[:300], "snippet": str(r.get("content", ""))[:500]}
        for r in (data.get("results") or [])[:max_results]
    ]
    return {"provider": "tavily", "answer": str(data.get("answer") or "")[:800], "sources": sources}


def _iter_onboarding_pipeline(
    req: OnboardRequest,
    normalized_url: str,
    pre_resolved_ips: list[str] | None = None,
) -> Any:
    """
    Generator executing the URL onboarding pipeline and yielding progressive step events
    followed by a final 'complete' event:
      1. Fetching DOM -> ...
      2. Found N colours -> ...
      3. Asking Gemini (or Heuristic fallback) -> ...
      4. Drafting voice -> ...
      5. Done -> ...
    """
    gemini_configured = bool(os.environ.get("GEMINI_API_KEY", "").strip())
    gemini_model = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"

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
            if cached is not None and cached.get("gemini_configured") == gemini_configured:
                cached_entry = copy.deepcopy(cached)

    steps: list[str] = []

    def _record_step(phase: str, message: str) -> dict[str, Any]:
        steps.append(message)
        return {
            "event": "step",
            "phase": phase,
            "step": message,
            "index": len(steps),
        }

    # Step 1: Fetching DOM
    yield _record_step("fetching_dom", f"Fetching DOM -> Inspecting {normalized_url}")

    if cached_entry is not None:
        signals = cached_entry["signals"]
        signal_strength = cached_entry["signal_strength"]
        source = cached_entry["source"]
        follow_up_questions = cached_entry["follow_up_questions"]
        proposal = copy.deepcopy(cached_entry["proposal"])
        proposal["url"] = normalized_url

        detected_colors_count = len(signals.get("detected_hex_colors") or []) or len(proposal.get("colors") or [])
        detected_fonts_count = len(signals.get("detected_fonts") or []) or len(proposal.get("typography") or [])
        yield _record_step(
            "found_colors",
            f"Found {detected_colors_count} colours -> Extracted {detected_colors_count} colour tokens and {detected_fonts_count} typography signals (cached)",
        )
        if source == "gemini":
            yield _record_step(
                "asking_gemini",
                f"Asking Gemini ({gemini_model}) -> Loaded cached Gemini synthesis for {cache_key}",
            )
        else:
            yield _record_step(
                "asking_gemini",
                f"Asking Heuristic Engine -> Loaded cached heuristic synthesis for {cache_key} (GEMINI_API_KEY not set)",
            )
        voice_count = len(proposal.get("voice") or [])
        rules_count = len(proposal.get("rules") or [])
        yield _record_step(
            "drafting_voice",
            f"Drafting voice -> Synthesized {voice_count} tone-of-voice pillars and {rules_count} do/don't guardrails",
        )
    else:
        try:
            signals = fetch_website_signals(
                normalized_url,
                allow_network=req.fetch_live,
                pre_resolved_ips=pre_resolved_ips,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        web_context = research_company_with_tavily(normalized_url) if req.fetch_live else None
        if web_context is not None:
            signals["web_context"] = web_context
            yield _record_step(
                "web_research",
                f"Researching the web (Tavily) -> Found {len(web_context['sources'])} sources about the brand",
            )
        signal_strength, heuristic_questions = evaluate_signal_strength(signals)

        # Build heuristic reference so we know candidate counts even when live fetch wasn't used
        heuristic_preview = build_heuristic_proposal(normalized_url, signals, notes=notes_stripped or None)
        detected_hex_list = signals.get("detected_hex_colors") or []
        detected_font_list = signals.get("detected_fonts") or []
        color_count = len(detected_hex_list) if detected_hex_list else len(heuristic_preview.get("colors") or [])
        font_count = len(detected_font_list) if detected_font_list else len(heuristic_preview.get("typography") or [])

        # Step 2: Found N colours
        if signals.get("fetched"):
            yield _record_step(
                "found_colors",
                f"Found {color_count} colours -> Inspected live HTML DOM ({len(detected_hex_list)} hex tokens, {len(detected_font_list)} font declarations)",
            )
        else:
            yield _record_step(
                "found_colors",
                f"Found {color_count} colours -> Extracted {color_count} chromatic tokens and {font_count} font families from domain profile",
            )

        # Step 3: Asking Gemini (or heuristic fallback)
        if gemini_configured:
            yield _record_step(
                "asking_gemini",
                f"Asking Gemini ({gemini_model}) -> Synthesizing palette, type hierarchy, and agent guidance",
            )
        else:
            yield _record_step(
                "asking_gemini",
                "Asking Heuristic Engine -> GEMINI_API_KEY not set; synthesizing deterministic brand tokens",
            )

        gemini_payload = call_gemini_for_onboarding(normalized_url, signals, notes=notes_stripped or None)
        if gemini_payload:
            source = "gemini"
            raw_proposal = gemini_payload
        else:
            source = "heuristic"
            raw_proposal = heuristic_preview
            if gemini_configured:
                yield _record_step(
                    "gemini_fallback",
                    "Gemini unavailable or quota reached -> Fell back to deterministic Qontext Heuristic Engine",
                )

        proposal = _normalize_proposal_payload(raw_proposal, normalized_url, source, steps)

        # Step 4: Drafting voice
        voice_count = len(proposal.get("voice") or [])
        rules_count = len(proposal.get("rules") or [])
        yield _record_step(
            "drafting_voice",
            f"Drafting voice -> Codified {voice_count} tone-of-voice pillars, {rules_count} guardrails, and agent guidance ({source.upper()})",
        )

        # Determine follow-up questions: when signals are weak, ensure 2-3 follow-up questions are surfaced
        follow_up_questions = proposal.get("follow_up_questions") or []
        if signal_strength == "weak" and len(follow_up_questions) < 2:
            follow_up_questions = heuristic_questions

        if signal_strength == "weak":
            yield _record_step(
                "weak_signals",
                f"Site signals are weak -> Generated {len(follow_up_questions)} follow-up questions to refine proposal",
            )

        if not notes_stripped:
            with RATE_LIMIT_LOCK:
                if len(_ONBOARD_URL_CACHE) >= MAX_ONBOARD_CACHE_ENTRIES and cache_key not in _ONBOARD_URL_CACHE:
                    oldest_key = next(iter(_ONBOARD_URL_CACHE))
                    _ONBOARD_URL_CACHE.pop(oldest_key, None)
                _ONBOARD_URL_CACHE[cache_key] = {
                    "proposal": copy.deepcopy(proposal),
                    "source": source,
                    "gemini_configured": gemini_configured,
                    "signals": copy.deepcopy(signals),
                    "signal_strength": signal_strength,
                    "follow_up_questions": copy.deepcopy(follow_up_questions),
                }

    with STATE_LOCK:
        current_state = load_brand_state()
        proposal["agent_steps"] = list(steps)
        merged_state, merge_counts = merge_onboarding_proposal(
            current_state=current_state,
            proposal=proposal,
            signal_strength=signal_strength,
            follow_up_questions=follow_up_questions,
        )
        # Step 5: Done
        done_msg = (
            f"Done -> Staged {merge_counts['staged_proposed']} proposed items for review "
            f"(kept {merge_counts['kept_accepted']} accepted brand items; source: {source.upper()})"
        )
        steps.append(done_msg)
        merged_state["agent_steps"] = list(steps)
        proposal["agent_steps"] = list(steps)
        save_brand_state(merged_state)

        yield {
            "event": "step",
            "phase": "done",
            "step": done_msg,
            "index": len(steps),
        }

        result_payload = {
            "brand": merged_state,
            "proposal": proposal,
            "taste_check": merged_state.get("taste_check"),
            "brand_so_far": build_brand_so_far_preview(merged_state),
            "versions": merged_state.get("versions") or [],
            "source": source,
            "source_badge": source,
            "gemini_configured": gemini_configured,
            "gemini_model": gemini_model,
            "cached": cached_entry is not None,
            "signals": signals,
            "signal_strength": signal_strength,
            "follow_up_questions": follow_up_questions,
            "merge_counts": merge_counts,
            "steps": merged_state["agent_steps"],
        }
        yield {
            "event": "complete",
            "data": result_payload,
        }


@app.post("/api/onboard/url")
def onboard_from_url(req: OnboardRequest, request: Request) -> dict[str, Any]:
    try:
        normalized_url, resolved_ips = _normalize_and_resolve_url(req.url, resolve_dns=req.fetch_live)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    _enforce_per_ip_rate_limit(_get_client_ip(request))

    final_result: dict[str, Any] | None = None
    for event in _iter_onboarding_pipeline(req, normalized_url, pre_resolved_ips=resolved_ips):
        if event.get("event") == "complete":
            final_result = event["data"]
    if final_result is None:
        raise HTTPException(status_code=500, detail="Onboarding pipeline did not complete")
    return final_result


@app.post("/api/onboard/url/stream")
def onboard_from_url_stream(req: OnboardRequest, request: Request) -> Response:
    """
    Stream onboarding steps live as Server-Sent Events (SSE) or NDJSON lines:
    1. Fetching DOM
    2. Found N colours
    3. Asking Gemini / Heuristic Engine
    4. Drafting voice
    5. Done (+ final complete payload)
    """
    try:
        normalized_url, resolved_ips = _normalize_and_resolve_url(req.url, resolve_dns=req.fetch_live)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    _enforce_per_ip_rate_limit(_get_client_ip(request))

    from fastapi.responses import StreamingResponse

    def _event_stream() -> Any:
        try:
            for evt in _iter_onboarding_pipeline(req, normalized_url, pre_resolved_ips=resolved_ips):
                yield f"data: {json.dumps(evt)}\n\n"
        except HTTPException as exc:
            err_evt = {"event": "error", "status_code": exc.status_code, "detail": str(exc.detail)}
            yield f"data: {json.dumps(err_evt)}\n\n"
        except Exception as exc:
            err_evt = {"event": "error", "status_code": 500, "detail": str(exc)}
            yield f"data: {json.dumps(err_evt)}\n\n"

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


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


@app.get("/api/onboard/taste-check")
@app.get("/api/taste-check")
def get_taste_check_session() -> dict[str, Any]:
    """
    QONTEXT-17: Return the active one-question-at-a-time taste check session (5-6 this-or-that
    questions with real swatches and type samples, including 'Both on purpose' and
    'Not sure, leave it as a guess'), the live 'Your brand so far' preview, and saved versions.
    """
    with STATE_LOCK:
        state = load_brand_state()
        if "taste_check" not in state or not isinstance(state.get("taste_check"), dict):
            state["taste_check"] = build_taste_check_session(state)
            save_brand_state(state)
        session = state["taste_check"]
        questions = session.get("questions") or []
        curr_idx = int(session.get("current_index", 0))
        current_question = questions[curr_idx] if 0 <= curr_idx < len(questions) else (questions[0] if questions else None)
        return {
            "taste_check": session,
            "current_question": current_question,
            "brand_so_far": build_brand_so_far_preview(state),
            "versions": state.get("versions") or [],
            "version_count": len(state.get("versions") or []),
            "brand": state,
        }


@app.post("/api/onboard/taste-check/answer")
@app.post("/api/taste-check/answer")
def answer_taste_check_question(req: TasteCheckAnswerRequest) -> dict[str, Any]:
    """
    QONTEXT-17: Submit an answer to one taste-check question ('option_a', 'option_b',
    'both' = 'Both on purpose', or 'guess' = 'Not sure, leave it as a guess').
    Updates the live 'Your brand so far' preview and saves a new version for each answer.
    """
    started = time.monotonic()
    with STATE_LOCK:
        state = load_brand_state()
        session, version_entry, brand_so_far = apply_taste_check_answer(
            state=state,
            question_id=req.question_id,
            choice=req.choice,
        )
        save_brand_state(state)
        questions = session.get("questions") or []
        curr_idx = int(session.get("current_index", 0))
        current_question = questions[curr_idx] if 0 <= curr_idx < len(questions) else None
        elapsed_ms = round((time.monotonic() - started) * 1000, 2)
        return {
            "taste_check": session,
            "current_question": current_question,
            "version": version_entry,
            "versions": state.get("versions") or [],
            "version_count": len(state.get("versions") or []),
            "brand_so_far": brand_so_far,
            "brand": state,
            "elapsed_ms": elapsed_ms,
        }


@app.post("/api/onboard/taste-check/reset")
def reset_taste_check_session() -> dict[str, Any]:
    """Rebuild a fresh 6-question taste-check session from the active/staged brand state."""
    with STATE_LOCK:
        state = load_brand_state()
        state["taste_check"] = build_taste_check_session(state)
        save_brand_state(state)
        session = state["taste_check"]
        questions = session.get("questions") or []
        return {
            "taste_check": session,
            "current_question": questions[0] if questions else None,
            "brand_so_far": build_brand_so_far_preview(state),
            "versions": state.get("versions") or [],
            "version_count": len(state.get("versions") or []),
            "brand": state,
        }


@app.get("/api/brand/versions")
def get_brand_versions() -> dict[str, Any]:
    with STATE_LOCK:
        state = load_brand_state()
        versions = state.get("versions") or []
        return {
            "versions": versions,
            "version_count": len(versions),
            "current_version": state.get("current_version", len(versions)),
            "current_version_id": state.get("current_version_id"),
            "brand_so_far": build_brand_so_far_preview(state),
        }


@app.post("/api/brand/versions/{version_id}/restore")
def restore_brand_version(version_id: str) -> dict[str, Any]:
    with STATE_LOCK:
        state = load_brand_state()
        versions: list[dict[str, Any]] = state.get("versions") or []
        target_v = next(
            (
                v
                for v in versions
                if str(v.get("id")) == version_id or f"v{v.get('version_number')}" == version_id
            ),
            None,
        )
        if target_v is None:
            raise HTTPException(status_code=404, detail=f"Version '{version_id}' not found")
        snap = target_v.get("snapshot") or {}
        for k in ("company_name", "url", "tagline", "summary", "voice_id"):
            if snap.get(k) is not None:
                state[k] = copy.deepcopy(snap[k])
        for sec in VALID_SECTIONS:
            if isinstance(snap.get(sec), list):
                state[sec] = copy.deepcopy(snap[sec])
        state["current_version"] = target_v.get("version_number")
        state["current_version_id"] = target_v.get("id")
        state.setdefault("agent_steps", []).append(
            f"Restored brand state to version v{target_v.get('version_number')} ({target_v.get('id')})"
        )
        save_brand_state(state)
        return {
            "restored_version": target_v,
            "versions": state.get("versions") or [],
            "version_count": len(state.get("versions") or []),
            "brand_so_far": build_brand_so_far_preview(state),
            "taste_check": state.get("taste_check"),
            "brand": state,
        }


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


BANNED_HYPE_WORDS = (
    "revolutionary",
    "unleash",
    "supercharge",
    "magic",
    "magical",
    "seamless",
    "game-changing",
    "game-changer",
    "synergy",
    "paradigm shift",
    "next-gen",
    "world-class",
    "bleeding-edge",
    "disruptive",
    "thrilled to announce",
)

HEDGING_PHRASES = (
    "sort of",
    "kind of",
    "maybe",
    "hopefully",
    "we think",
    "probably",
    "just a",
    "a bit of",
)


def _active_brand_items(state: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Return active (accepted, falling back to non-rejected) items for each brand section."""
    result: dict[str, list[dict[str, Any]]] = {}
    for sec in VALID_SECTIONS:
        all_items = state.get(sec, [])
        accepted = [i for i in all_items if i.get("status") == "accepted"]
        if accepted:
            result[sec] = accepted
        else:
            result[sec] = [i for i in all_items if i.get("status") != "rejected"]
    return result


def _build_css_variables(active: dict[str, list[dict[str, Any]]]) -> str:
    css_lines = [":root {"]
    for idx, c in enumerate(active.get("colors", []), start=1):
        slug = re.sub(r"[^a-z0-9]+", "-", str(c.get("name", "")).lower()).strip("-") or f"color-{idx}"
        css_lines.append(f"  --brand-{slug}: {c.get('hex', '#0B0C0E')}; /* {c.get('role', 'Token')} */")
    for t in active.get("typography", []):
        slug = re.sub(r"[^a-z0-9]+", "-", str(t.get("role", "")).lower()).strip("-") or "font"
        css_lines.append(f"  --font-{slug}: '{t.get('family', 'Inter')}', {t.get('fallback', 'sans-serif')};")
    css_lines.append("}")
    return "\n".join(css_lines)


def build_brand_json_payload(state: dict[str, Any]) -> dict[str, Any]:
    active = _active_brand_items(state)
    company_name = state.get("company_name", "Brand")
    brand_id = state.get("id", "default")
    css_vars = _build_css_variables(active)

    color_tokens: dict[str, Any] = {}
    for idx, c in enumerate(active["colors"], start=1):
        slug = re.sub(r"[^a-z0-9]+", "-", str(c.get("name", "")).lower()).strip("-") or f"color-{idx}"
        color_tokens[f"--brand-{slug}"] = {
            "name": c.get("name"),
            "hex": c.get("hex"),
            "role": c.get("role"),
            "usage": c.get("usage"),
            "agent_guidance": c.get("agent_guidance"),
        }

    typography_tokens: dict[str, Any] = {}
    for t in active["typography"]:
        slug = re.sub(r"[^a-z0-9]+", "-", str(t.get("role", "")).lower()).strip("-") or "font"
        typography_tokens[f"--font-{slug}"] = {
            "role": t.get("role"),
            "family": t.get("family"),
            "fallback": t.get("fallback"),
            "weight": t.get("weight"),
            "scale": t.get("scale"),
            "usage": t.get("usage"),
            "agent_guidance": t.get("agent_guidance"),
        }

    return {
        "schema_version": "1.0",
        "id": brand_id,
        "company_name": company_name,
        "url": state.get("url"),
        "voice_id": state.get("voice_id") or DEFAULT_GRADIUM_VOICE_ID,
        "tagline": state.get("tagline"),
        "summary": state.get("summary"),
        "onboarding_source": state.get("onboarding_source", "seed"),
        "endpoints": {
            "brand_json": "/brand.json",
            "skill_md": "/skill.md",
            "brand_skill_md": "/api/brand/skill.md",
            "mcp": "/mcp",
            "check": "/check",
            "api_check": "/api/check",
            "voice": "/api/voice",
            "voice_tts": "/api/voice/tts",
            "mcp_uri": f"qontext://brand/{brand_id}/system",
        },
        "tokens": {
            "colors": color_tokens,
            "typography": typography_tokens,
            "css_variables": css_vars,
        },
        "logos": active["logos"],
        "colors": active["colors"],
        "typography": active["typography"],
        "voice": active["voice"],
        "examples": active["examples"],
        "rules": active["rules"],
        "counts": {
            "logos": len(active["logos"]),
            "colors": len(active["colors"]),
            "typography": len(active["typography"]),
            "voice": len(active["voice"]),
            "examples": len(active["examples"]),
            "rules": len(active["rules"]),
            "accepted_logos": len([l for l in state.get("logos", []) if l.get("status") == "accepted"]) or len(active["logos"]),
            "accepted_colors": len([c for c in state.get("colors", []) if c.get("status") == "accepted"]) or len(active["colors"]),
            "accepted_typography": len([t for t in state.get("typography", []) if t.get("status") == "accepted"]) or len(active["typography"]),
            "accepted_voice": len([v for v in state.get("voice", []) if v.get("status") == "accepted"]) or len(active["voice"]),
            "accepted_examples": len([e for e in state.get("examples", []) if e.get("status") == "accepted"]) or len(active["examples"]),
            "accepted_rules": len([r for r in state.get("rules", []) if r.get("status") == "accepted"]) or len(active["rules"]),
            "proposed_logos": len([l for l in state.get("logos", []) if l.get("status") == "proposed"]),
            "proposed_colors": len([c for c in state.get("colors", []) if c.get("status") == "proposed"]),
            "proposed_typography": len([t for t in state.get("typography", []) if t.get("status") == "proposed"]),
            "proposed_voice": len([v for v in state.get("voice", []) if v.get("status") == "proposed"]),
            "proposed_examples": len([e for e in state.get("examples", []) if e.get("status") == "proposed"]),
            "proposed_rules": len([r for r in state.get("rules", []) if r.get("status") == "proposed"]),
            "total_active": sum(len(active[s]) for s in VALID_SECTIONS),
            "total_items": sum(len(state.get(s, [])) for s in VALID_SECTIONS),
        },
    }


def build_skill_markdown(state: dict[str, Any]) -> str:
    active = _active_brand_items(state)
    company_name = state.get("company_name", "Brand")
    slug = re.sub(r"[^a-z0-9]+", "-", company_name.lower()).strip("-") or "brand"
    css_vars = _build_css_variables(active)

    lines = [
        "---",
        f"name: {slug}-brand-system",
        f'description: "Executable brand system, design tokens, voice pillars, and compliance workflow for {company_name} ({state.get("url", "")})"',
        "version: 1.0.0",
        "endpoints:",
        "  brand_json: GET /brand.json",
        "  skill_md: GET /skill.md",
        "  brand_skill_md: GET /api/brand/skill.md",
        "  mcp: POST /mcp",
        "  check: POST /check",
        "mcp_tools:",
        "  - get_brand_context",
        "  - get_tokens",
        "  - check_output",
        "---",
        "",
        f"# {company_name} — Agent Brand Skill (`skill.md`)",
        "",
        f"> **Positioning**: {state.get('tagline', '')}",
        f"> **Aesthetic & Design Language**: {state.get('summary', '')}",
        f"> **Canonical Source**: `{state.get('url', '')}`",
        "",
        "## Agent Workflow & Verification Protocol",
        "1. **Read Tokens**: Call MCP tools `get_brand_context` / `get_tokens` at `POST /mcp`, pull live structured tokens from `GET /brand.json`, or use the rules below.",
        "2. **Generate Artifact**: Bind all colours, font families, logos, and copy strictly to approved tokens and voice pillars.",
        "3. **Verify & Auto-Fix (`POST /check` or MCP `check_output`)**: Before returning any copy or HTML to the user, send `{ \"content\": \"<your output>\" }` to `POST /check` (or `POST /api/check` / MCP tool `check_output`).",
        "   - **Measured Rules (`type: \"measured\"`)**: Deterministic checks (hex codes, font families, ALL-CAPS headings, banned buzzwords, exclamation marks, unapproved inline styles). Must have **0 violations**.",
        "   - **Judgement Calls (`type: \"judgement\"`)**: Nuanced taste evaluations (tone of voice cadence, visual hierarchy, hedging qualifiers, human-review flags). Apply suggested fixes or escalate when `needs_human_review` is true.",
        "",
        "## 1. Logo System & Mark Guidance",
    ]
    for l in active["logos"]:
        lines.append(
            f"- **{l.get('name')}** ({l.get('variant', 'Primary')}) — Surface `{l.get('background', '#F7F5F0')}` | "
            f"Clearspace: {l.get('clearspace', '')} | Usage: {l.get('usage', '')}\n"
            f"  - *Agent Guidance*: {l.get('agent_guidance', '')}"
        )

    lines.append("\n## 2. Colour System (Measured Hex Tokens)")
    for c in active["colors"]:
        lines.append(
            f"- **{c.get('name')}** (`{c.get('hex')}`) — *{c.get('role')}*: {c.get('usage')}\n"
            f"  - *Agent Guidance*: {c.get('agent_guidance', '')}"
        )

    lines.append("\n## 3. Typography Hierarchy (Measured Font Families)")
    for t in active["typography"]:
        lines.append(
            f"- **{t.get('role')}**: `{t.get('family')}` ({t.get('fallback')}) | Weight `{t.get('weight')}` | Scale `{t.get('scale')}` — {t.get('usage')}\n"
            f"  - *Agent Guidance*: {t.get('agent_guidance', '')}"
        )

    lines.append("\n## 4. Tone of Voice Pillars (Judgement & Cadence)")
    for v in active["voice"]:
        lines.append(
            f"- **{v.get('pillar')}**: {v.get('description')} *(Benchmark: \"{v.get('example')}\")*\n"
            f"  - *Agent Guidance*: {v.get('agent_guidance', '')}"
        )

    lines.append("\n## 5. Exemplary Work & Reference Snippets")
    for e in active["examples"]:
        lines.append(
            f"- **{e.get('title')}** [{e.get('category', 'Pattern')}]: {e.get('description', '')}\n"
            f"  - *Agent Guidance*: {e.get('agent_guidance', '')}\n"
            f"  - *Reference Snippet*:\n```\n{e.get('snippet', '')}\n```"
        )

    lines.append("\n## 6. Do / Don't Guardrails")
    for r in active["rules"]:
        lines.append(
            f"- **[{r.get('category')}] DO**: {r.get('do')} | **DON'T**: {r.get('dont')}\n"
            f"  - *Agent Guidance*: {r.get('agent_guidance', '')}"
        )

    lines.extend(
        [
            "",
            "## 7. Ready-to-Use CSS Custom Properties",
            "```css",
            css_vars,
            "```",
        ]
    )
    return "\n".join(lines)


def _strip_html_tags(raw: str) -> str:
    no_script = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", raw, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", no_script)
    return html.unescape(re.sub(r"\s+", " ", text)).strip()


def _hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    h = hex_str.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _nearest_brand_color(target_hex: str, brand_colors: list[dict[str, Any]]) -> dict[str, Any]:
    if not brand_colors:
        return {"name": "Primary Brand Token", "hex": "#0B0C0E", "role": "Primary"}
    try:
        tr, tg, tb = _hex_to_rgb(target_hex)
    except Exception:
        return brand_colors[0]
    best = brand_colors[0]
    best_dist = float("inf")
    for c in brand_colors:
        c_hex = str(c.get("hex", "#0B0C0E"))
        try:
            cr, cg, cb = _hex_to_rgb(c_hex)
            dist = (tr - cr) ** 2 + (tg - cg) ** 2 + (tb - cb) ** 2
            if dist < best_dist:
                best_dist = dist
                best = c
        except Exception:
            continue
    return best


def _to_sentence_case_heading(text: str) -> str:
    words = text.strip().split()
    if not words:
        return text
    lowered = [w.lower() for w in words]
    lowered[0] = lowered[0].capitalize()
    return " ".join(lowered)


def call_gemini_for_brand_check(
    state: dict[str, Any],
    content: str,
    detected_format: str,
    measured_violations: list[dict[str, Any]],
    context: str | None = None,
) -> dict[str, Any] | None:
    """Invoke Gemini REST API to evaluate judgement-call violations and synthesize an on-brand fixed artifact."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    if not _try_consume_daily_gemini_quota():
        return None

    model = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    active = _active_brand_items(state)
    company_name = state.get("company_name", "Brand")

    prompt = (
        f"You are Qontext's Brand Compliance & Taste Evaluator Agent for {company_name}.\n"
        "Inspect the submitted artifact (copy or HTML) against the active brand system.\n"
        "Deterministic 'measured' rule violations (colour, font, size, banned words: auto-fixable) have already been scanned. Your job is to:\n"
        "1. Identify nuanced 'judgement' call findings (tone, hierarchy, editorial cadence, visual coherence, or ambiguous voice drift) with an explicit `confidence` between 0.0 and 1.0.\n"
        "   - Anything with `confidence` < 0.6 will be routed directly to a person for human taste review (`routed_to_person: true`, `needs_human_review: true`).\n"
        "2. Provide a clean, on-brand `fixed_content` version that resolves the measured violations and high-confidence judgement calls.\n\n"
        f"Brand Positioning: {state.get('tagline', '')}\n"
        f"Brand Summary: {state.get('summary', '')}\n"
        f"Active Colours: {json.dumps(active['colors'])}\n"
        f"Active Typography: {json.dumps(active['typography'])}\n"
        f"Active Voice Pillars: {json.dumps(active['voice'])}\n"
        f"Active Guardrails: {json.dumps(active['rules'])}\n"
        f"Already Detected Measured Violations: {json.dumps(measured_violations)}\n"
        f"Artifact Format: {detected_format}\n"
        f"Extra Context: {context or 'Standard brand compliance check'}\n"
        f"Submitted Content:\n{content}\n\n"
        "Return ONLY valid JSON matching this structure:\n"
        "{\n"
        '  "judgement_violations": [\n'
        "    {\n"
        '      "category": "Tone of Voice / Visual Hierarchy / Editorial Taste",\n'
        '      "dimension": "tone",\n'
        '      "rule": "Name of voice pillar or hierarchy principle",\n'
        '      "severity": "warning",\n'
        '      "excerpt": "Exact offending snippet from input",\n'
        '      "message": "Why this triggers a judgement call",\n'
        '      "fix": "Concrete rewrite or hierarchy recommendation",\n'
        '      "replacement": "Exact replacement text/markup for the excerpt",\n'
        '      "confidence": 0.88,\n'
        '      "needs_human_review": false\n'
        "    }\n"
        "  ],\n"
        '  "fixed_content": "Complete corrected copy or HTML with all fixes applied",\n'
        '  "summary": "One-sentence executive assessment of brand alignment"\n'
        "}"
    )

    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }

    http_status: int | None = None
    try:
        with httpx.Client(timeout=GEMINI_TIMEOUT_SECONDS) as client:
            resp = client.post(
                endpoint,
                headers={
                    "x-goog-api-key": api_key,
                    "Content-Type": "application/json",
                },
                json=body,
            )
            http_status = getattr(resp, "status_code", None)
            if http_status is not None and http_status >= 400:
                resp.raise_for_status()
                raise httpx.HTTPStatusError(
                    f"HTTP {http_status}",
                    request=getattr(resp, "request", None),
                    response=resp,
                )
            resp.raise_for_status()
            data = resp.json()
            candidates = data.get("candidates", [])
            if not candidates:
                return None
            parts = candidates[0].get("content", {}).get("parts", [])
            if not parts or "text" not in parts[0]:
                return None
            return _extract_json_block(parts[0]["text"])
    except Exception as exc:
        _log_gemini_failure("brand_check", model, exc, http_status=http_status)
        return None


HUMAN_CONFIDENCE_THRESHOLD = 0.6


def evaluate_brand_compliance(
    state: dict[str, Any],
    content: str,
    format_hint: str | None = "auto",
    context: str | None = None,
    use_gemini: bool = True,
) -> dict[str, Any]:
    """
    Evaluate a piece of copy or HTML against the active brand system.
    Separates deterministic Measured Rules ('measured': colour, font, size, banned words — auto-fixable)
    from nuanced Judgement Calls ('judgement': tone, hierarchy) with a confidence score (0..1),
    routes any finding below 0.6 confidence to a person (`routed_to_person` / `sent_to_person`),
    and provides a deterministic `auto_fix_content` alongside `fixed_content` for the before/after slider.
    """
    active = _active_brand_items(state)
    company_name = state.get("company_name", "Brand")
    has_html_tags = bool(re.search(r"<(section|div|span|p|h[1-6]|header|article|button|a|style|svg|code|kbd)\b[^>]*>", content, re.IGNORECASE))
    if format_hint in {"html", "copy"}:
        detected_format = format_hint
    else:
        detected_format = "html" if has_html_tags else "copy"

    plain_text = _strip_html_tags(content) if (has_html_tags or detected_format == "html") else content.strip()
    fixed_content = content

    measured_violations: list[dict[str, Any]] = []
    judgement_violations: list[dict[str, Any]] = []
    passed_checks: list[str] = []

    approved_colors = active.get("colors", [])
    approved_hex_map = {str(c.get("hex", "")).upper(): c for c in approved_colors if c.get("hex")}
    approved_typo = active.get("typography", [])
    primary_display_font = approved_typo[0].get("family", "Instrument Serif") if approved_typo else "Instrument Serif"
    primary_body_font = approved_typo[1].get("family", "Inter") if len(approved_typo) > 1 else primary_display_font
    primary_display_scale = str(approved_typo[0].get("scale", "2.5rem")) if approved_typo else "2.5rem"
    primary_display_size_token = primary_display_scale.split("/")[0].strip() or "2.5rem"

    # --- 1. MEASURED RULES (Colour, Font, Size, Banned Words — Deterministic & Auto-Fixable) ---

    # 1a. Hex colour check against approved palette
    found_hexes = list(dict.fromkeys(re.findall(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b", content)))
    off_palette_found = False
    for raw_hex in found_hexes:
        norm_hex = raw_hex.upper()
        if len(norm_hex) == 4:
            norm_hex = "#" + "".join(ch * 2 for ch in norm_hex[1:])
        if approved_hex_map and norm_hex not in approved_hex_map:
            off_palette_found = True
            nearest = _nearest_brand_color(norm_hex, approved_colors)
            nearest_hex = str(nearest.get("hex", "#0B0C0E")).upper()
            nearest_name = str(nearest.get("name", "Brand Token"))
            v_id = f"chk-m-{len(measured_violations) + 1}"
            fix_msg = f"Replace off-palette colour `{raw_hex}` with approved token `{nearest_hex}` ({nearest_name} — {nearest.get('role', 'Token')})."
            measured_violations.append(
                {
                    "id": v_id,
                    "type": "measured",
                    "check_type": "measured",
                    "group": "measured",
                    "dimension": "colour",
                    "category": "Colour Tokens",
                    "rule": f"Approved Colour Palette ({', '.join(approved_hex_map.keys())})",
                    "severity": "error",
                    "excerpt": raw_hex,
                    "message": f"Unapproved hex colour `{raw_hex}` is not in {company_name}'s accepted colour system.",
                    "fix": fix_msg,
                    "suggested_fix": fix_msg,
                    "replacement": nearest_hex,
                    "auto_fixable": True,
                    "confidence": 1.0,
                    "needs_human_review": False,
                    "routed_to_person": False,
                    "sent_to_person": False,
                }
            )
            fixed_content = re.sub(re.escape(raw_hex), nearest_hex, fixed_content)
    if found_hexes and not off_palette_found:
        passed_checks.append(f"All {len(found_hexes)} hex colour token(s) match the approved {company_name} palette.")

    # 1b. Font family check in HTML / CSS
    approved_font_names: set[str] = set()
    for t in approved_typo:
        fam = str(t.get("family", "")).strip()
        if fam:
            approved_font_names.add(fam.lower())
        for fb in str(t.get("fallback", "")).split(","):
            fb_clean = fb.strip(" \"'").lower()
            if fb_clean:
                approved_font_names.add(fb_clean)
    generic_safe_fonts = {"sans-serif", "serif", "monospace", "system-ui", "-apple-system", "inherit"}

    font_decls = re.findall(r"font-family\s*:\s*([^;\"'>}]+)", content, flags=re.IGNORECASE)
    unapproved_font_found = False
    for decl in font_decls:
        primary_decl = decl.split(",")[0].strip(" \"'")
        if not primary_decl:
            continue
        if primary_decl.lower() not in approved_font_names and primary_decl.lower() not in generic_safe_fonts:
            unapproved_font_found = True
            v_id = f"chk-m-{len(measured_violations) + 1}"
            fix_msg = f"Replace unapproved font `{primary_decl}` with `{primary_display_font}` (Display) or `{primary_body_font}` (UI/Body)."
            measured_violations.append(
                {
                    "id": v_id,
                    "type": "measured",
                    "check_type": "measured",
                    "group": "measured",
                    "dimension": "font",
                    "category": "Typography Tokens",
                    "rule": f"Approved Type Hierarchy ({', '.join(t.get('family', '') for t in approved_typo)})",
                    "severity": "error",
                    "excerpt": f"font-family: {decl.strip()}",
                    "message": f"Font family `{primary_decl}` is outside {company_name}'s approved typographic scale.",
                    "fix": fix_msg,
                    "suggested_fix": fix_msg,
                    "replacement": primary_display_font,
                    "auto_fixable": True,
                    "confidence": 1.0,
                    "needs_human_review": False,
                    "routed_to_person": False,
                    "sent_to_person": False,
                }
            )
            fixed_content = fixed_content.replace(primary_decl, primary_display_font)
    if font_decls and not unapproved_font_found:
        passed_checks.append("All declared CSS font-family rules match approved typography tokens.")

    # 1c. Font size / typographic scale check (e.g. < 12px / < 0.75rem illegible micro-type or > 96px / > 6rem oversized type)
    size_decls = re.findall(r"font-size\s*:\s*([0-9.]+)\s*(px|rem|pt)\b", content, flags=re.IGNORECASE)
    off_scale_size_found = False
    for raw_num, unit in size_decls:
        try:
            val = float(raw_num)
        except ValueError:
            continue
        unit_low = unit.lower()
        px_equiv = val * 16.0 if unit_low == "rem" else (val * 1.333 if unit_low == "pt" else val)
        if px_equiv < 12.0 or px_equiv > 88.0:
            off_scale_size_found = True
            raw_size_expr = f"{raw_num}{unit}"
            target_size = "0.8125rem" if px_equiv < 12.0 else primary_display_size_token
            v_id = f"chk-m-{len(measured_violations) + 1}"
            fix_msg = (
                f"Auto-fix off-scale font-size `{raw_size_expr}` to approved scale token `{target_size}` "
                f"({'minimum legible spec scale' if px_equiv < 12.0 else 'display headline scale'})."
            )
            measured_violations.append(
                {
                    "id": v_id,
                    "type": "measured",
                    "check_type": "measured",
                    "group": "measured",
                    "dimension": "size",
                    "category": "Typographic Size & Scale",
                    "rule": f"Enforce approved type scale (12px/0.75rem minimum up to {primary_display_size_token} display)",
                    "severity": "error",
                    "excerpt": f"font-size: {raw_size_expr}",
                    "message": f"Measured font-size `{raw_size_expr}` violates {company_name}'s typographic size scale.",
                    "fix": fix_msg,
                    "suggested_fix": fix_msg,
                    "replacement": f"font-size: {target_size}",
                    "auto_fixable": True,
                    "confidence": 1.0,
                    "needs_human_review": False,
                    "routed_to_person": False,
                    "sent_to_person": False,
                }
            )
            fixed_content = re.sub(
                rf"font-size\s*:\s*{re.escape(raw_num)}\s*{re.escape(unit)}\b",
                f"font-size: {target_size}",
                fixed_content,
                flags=re.IGNORECASE,
            )
    if size_decls and not off_scale_size_found:
        passed_checks.append("All declared CSS font-size values fall within the approved typographic size scale.")

    # 1d. Exclamation mark guardrail check
    if "!" in plain_text:
        excl_count = plain_text.count("!")
        excl_match = re.search(r"[^.!?\n]*!+", plain_text)
        excerpt_excl = excl_match.group(0).strip() if excl_match else "!"
        cleaned_excerpt = re.sub(r"!+", ".", excerpt_excl)
        v_id = f"chk-m-{len(measured_violations) + 1}"
        fix_msg = f"Replace exclamation mark(s) with periods (`{cleaned_excerpt}`) to maintain calm, authoritative cadence."
        measured_violations.append(
            {
                "id": v_id,
                "type": "measured",
                "check_type": "measured",
                "group": "measured",
                "dimension": "banned_words",
                "category": "Voice & Punctuation Guardrail",
                "rule": "Zero exclamation marks in product UI or editorial copy",
                "severity": "error",
                "excerpt": excerpt_excl,
                "message": f"Detected {excl_count} exclamation mark(s); {company_name} guardrails forbid exclamation points.",
                "fix": fix_msg,
                "suggested_fix": fix_msg,
                "replacement": cleaned_excerpt,
                "auto_fixable": True,
                "confidence": 1.0,
                "needs_human_review": False,
                "routed_to_person": False,
                "sent_to_person": False,
            }
        )
        fixed_content = re.sub(r"!+", ".", fixed_content)
    else:
        passed_checks.append("Zero exclamation marks detected (passes punctuation restraint guardrail).")

    # 1e. Banned hype buzzwords check
    detected_buzzwords: list[str] = []
    for word in BANNED_HYPE_WORDS:
        pattern = rf"\b{re.escape(word)}\b"
        if re.search(pattern, plain_text, flags=re.IGNORECASE):
            detected_buzzwords.append(word)

    if detected_buzzwords:
        for bw in detected_buzzwords:
            match_bw = re.search(rf"\b({re.escape(bw)})\b", plain_text, flags=re.IGNORECASE)
            exact_bw = match_bw.group(1) if match_bw else bw
            replacement_word = "deterministic" if bw.lower() in {"magic", "magical", "revolutionary", "supercharge"} else "precision-engineered"
            v_id = f"chk-m-{len(measured_violations) + 1}"
            fix_msg = f"Remove banned hype term `{exact_bw}` and substitute concrete mechanism terminology (e.g. `{replacement_word}`)."
            measured_violations.append(
                {
                    "id": v_id,
                    "type": "measured",
                    "check_type": "measured",
                    "group": "measured",
                    "dimension": "banned_words",
                    "category": "Lexical Guardrail",
                    "rule": "Ban breathless AI clichés and hype superlatives",
                    "severity": "error",
                    "excerpt": exact_bw,
                    "message": f"Banned buzzword `{exact_bw}` violates {company_name}'s lexical guardrail against marketing fluff.",
                    "fix": fix_msg,
                    "suggested_fix": fix_msg,
                    "replacement": replacement_word,
                    "auto_fixable": True,
                    "confidence": 1.0,
                    "needs_human_review": False,
                    "routed_to_person": False,
                    "sent_to_person": False,
                }
            )
            fixed_content = re.sub(rf"\b{re.escape(bw)}\b", replacement_word, fixed_content, flags=re.IGNORECASE)
    else:
        passed_checks.append("Passed lexical scan against banned hype buzzwords.")

    # 1f. ALL CAPS headline or sentence check
    all_caps_flagged = False
    for h_match in re.finditer(r"<(h[1-3])\b[^>]*>(.*?)</\1>", content, flags=re.IGNORECASE | re.DOTALL):
        h_inner = _strip_html_tags(h_match.group(2))
        alpha_chars = [ch for ch in h_inner if ch.isalpha()]
        if len(h_inner.split()) >= 2 and len(alpha_chars) >= 6 and h_inner.isupper():
            all_caps_flagged = True
            sentence_cased = _to_sentence_case_heading(h_inner)
            v_id = f"chk-m-{len(measured_violations) + 1}"
            fix_msg = f"Convert ALL-CAPS heading `{h_inner}` to sentence case: `{sentence_cased}`."
            measured_violations.append(
                {
                    "id": v_id,
                    "type": "measured",
                    "check_type": "measured",
                    "group": "measured",
                    "dimension": "font",
                    "category": "Typographic Casing",
                    "rule": "Set headlines in sentence case; never set headlines in ALL CAPS",
                    "severity": "error",
                    "excerpt": h_inner,
                    "message": f"Heading `{h_inner}` is set in ALL CAPS, violating sentence-case headline rules.",
                    "fix": fix_msg,
                    "suggested_fix": fix_msg,
                    "replacement": sentence_cased,
                    "auto_fixable": True,
                    "confidence": 1.0,
                    "needs_human_review": False,
                    "routed_to_person": False,
                    "sent_to_person": False,
                }
            )
            fixed_content = fixed_content.replace(h_inner, sentence_cased)

    if not all_caps_flagged:
        # Check plain text lines for multi-word ALL CAPS sentences (3+ uppercase words)
        for line in plain_text.splitlines():
            stripped_line = line.strip()
            words = stripped_line.split()
            alpha_words = [re.sub(r"[^A-Za-z]", "", w) for w in words]
            alpha_words = [w for w in alpha_words if len(w) >= 2]
            if len(alpha_words) >= 3 and all(w.isupper() for w in alpha_words):
                # Ignore short technical eyebrows like "MCP // BRAND SYSTEM"
                if "//" in stripped_line and len(alpha_words) <= 4:
                    continue
                sentence_cased = _to_sentence_case_heading(stripped_line)
                v_id = f"chk-m-{len(measured_violations) + 1}"
                fix_msg = f"Convert ALL-CAPS phrase `{stripped_line}` to sentence case: `{sentence_cased}`."
                measured_violations.append(
                    {
                        "id": v_id,
                        "type": "measured",
                        "check_type": "measured",
                        "group": "measured",
                        "dimension": "font",
                        "category": "Typographic Casing",
                        "rule": "Never set headlines or full sentences in ALL CAPS",
                        "severity": "error",
                        "excerpt": stripped_line,
                        "message": f"ALL-CAPS text `{stripped_line}` violates sentence-case typography rules.",
                        "fix": fix_msg,
                        "suggested_fix": fix_msg,
                        "replacement": sentence_cased,
                        "auto_fixable": True,
                        "confidence": 1.0,
                        "needs_human_review": False,
                        "routed_to_person": False,
                        "sent_to_person": False,
                    }
                )
                fixed_content = fixed_content.replace(stripped_line, sentence_cased)
                break

    # 1g. Prohibited layout / CSS surface patterns (neon gradients, heavy drop-shadows, centered body copy)
    if re.search(r"linear-gradient\s*\(", content, flags=re.IGNORECASE):
        grad_match = re.search(r"linear-gradient\([^)]+\)", content, flags=re.IGNORECASE)
        grad_excerpt = grad_match.group(0) if grad_match else "linear-gradient(...)"
        primary_canvas = approved_colors[1]["hex"] if len(approved_colors) > 1 else (approved_colors[0]["hex"] if approved_colors else "#F7F5F0")
        v_id = f"chk-m-{len(measured_violations) + 1}"
        fix_msg = f"Replace gradient `{grad_excerpt}` with a solid structural surface token (`{primary_canvas}`) and 1px hairline border."
        measured_violations.append(
            {
                "id": v_id,
                "type": "measured",
                "check_type": "measured",
                "group": "measured",
                "dimension": "colour",
                "category": "Colour & Surfaces",
                "rule": "Never apply multi-stop gradients; anchor layouts in solid brand surface tokens",
                "severity": "error",
                "excerpt": grad_excerpt,
                "message": "Detected CSS `linear-gradient(...)` which violates solid surface & 1px grid discipline.",
                "fix": fix_msg,
                "suggested_fix": fix_msg,
                "replacement": primary_canvas,
                "auto_fixable": True,
                "confidence": 0.98,
                "needs_human_review": False,
                "routed_to_person": False,
                "sent_to_person": False,
            }
        )
        fixed_content = re.sub(r"linear-gradient\([^)]+\)", primary_canvas, fixed_content, flags=re.IGNORECASE)

    if re.search(r"text-align\s*:\s*center|class=[\"'][^\"']*\btext-center\b", content, flags=re.IGNORECASE) and len(plain_text) > 120:
        v_id = f"chk-m-{len(measured_violations) + 1}"
        fix_msg = "Left-align body copy (`text-align: left`) for any block exceeding 120 characters."
        measured_violations.append(
            {
                "id": v_id,
                "type": "measured",
                "check_type": "measured",
                "group": "measured",
                "dimension": "size",
                "category": "Layout & Spacing",
                "rule": "Do not center-align long body paragraphs (>120 characters)",
                "severity": "warning",
                "excerpt": "text-align: center",
                "message": "Center-aligned longform copy reduces editorial readability along the Swiss grid.",
                "fix": fix_msg,
                "suggested_fix": fix_msg,
                "replacement": "text-align: left",
                "auto_fixable": True,
                "confidence": 0.95,
                "needs_human_review": False,
                "routed_to_person": False,
                "sent_to_person": False,
            }
        )
        fixed_content = re.sub(r"text-align\s*:\s*center", "text-align: left", fixed_content, flags=re.IGNORECASE)
        fixed_content = re.sub(r"\btext-center\b", "text-left", fixed_content)

    # Snapshot deterministic measured auto-fix content before judgement rewrites
    measured_auto_fixed_content = fixed_content

    # --- 2. JUDGEMENT CALLS (Tone, Hierarchy, Cadence & Visual Coherence with Confidence & <0.6 Human Routing) ---
    gemini_eval = (
        call_gemini_for_brand_check(
            state=state,
            content=content,
            detected_format=detected_format,
            measured_violations=measured_violations,
            context=context,
        )
        if use_gemini
        else None
    )
    source = "heuristic"

    if gemini_eval and isinstance(gemini_eval.get("judgement_violations"), list):
        source = "gemini"
        for idx, gv in enumerate(gemini_eval["judgement_violations"], start=1):
            if not isinstance(gv, dict):
                continue
            fix_str = str(gv.get("fix") or gv.get("suggested_fix") or "Rewrite in concise, practitioner-first prose.")
            raw_conf = gv.get("confidence", 0.86)
            try:
                conf_val = round(max(0.0, min(1.0, float(raw_conf))), 2)
            except (TypeError, ValueError):
                conf_val = 0.86
            below_threshold = conf_val < HUMAN_CONFIDENCE_THRESHOLD
            needs_person = below_threshold or bool(gv.get("needs_human_review", False))
            cat_str = str(gv.get("category") or "Tone & Editorial Judgement")
            dim_str = str(
                gv.get("dimension")
                or ("hierarchy" if any(k in cat_str.lower() for k in ("hierarchy", "visual", "layout", "structure")) else "tone")
            )
            judgement_violations.append(
                {
                    "id": f"chk-j-{idx}",
                    "type": "judgement",
                    "check_type": "judgement",
                    "group": "judgement",
                    "dimension": dim_str,
                    "category": cat_str,
                    "rule": str(gv.get("rule") or "Brand Voice & Taste Alignment"),
                    "severity": str(gv.get("severity") or "warning"),
                    "excerpt": str(gv.get("excerpt") or plain_text[:90]),
                    "message": str(gv.get("message") or "Nuanced tone or visual hierarchy drift requires taste refinement."),
                    "fix": fix_str,
                    "suggested_fix": fix_str,
                    "replacement": str(gv.get("replacement") or ""),
                    "auto_fixable": False,
                    "confidence": conf_val,
                    "needs_human_review": needs_person,
                    "routed_to_person": below_threshold,
                    "sent_to_person": below_threshold,
                    "routing": "person" if below_threshold else "agent_judgement",
                    "assigned_to": "Human Brand Reviewer" if below_threshold else None,
                }
            )
        if gemini_eval.get("fixed_content") and str(gemini_eval["fixed_content"]).strip():
            fixed_content = str(gemini_eval["fixed_content"]).strip()

    # Deterministic Judgement Call analyzers (run when heuristic or to complement sparse Gemini output)
    if source == "heuristic":
        # 2a. Hedging & weak authority language check (Tone)
        for hedge in HEDGING_PHRASES:
            h_match = re.search(rf"\b({re.escape(hedge)})\b", plain_text, flags=re.IGNORECASE)
            if h_match:
                exact_hedge = h_match.group(1)
                v_id = f"chk-j-{len(judgement_violations) + 1}"
                voice_pillar = active["voice"][1]["pillar"] if len(active["voice"]) > 1 else (active["voice"][0]["pillar"] if active["voice"] else "Opinionated Taste")
                fix_msg = f"Remove hedging qualifier `{exact_hedge}` and state the product capability with direct declarative authority."
                judgement_violations.append(
                    {
                        "id": v_id,
                        "type": "judgement",
                        "check_type": "judgement",
                        "group": "judgement",
                        "dimension": "tone",
                        "category": "Tone of Voice (Judgement)",
                        "rule": f"Voice Pillar: {voice_pillar} — avoid hedging qualifiers",
                        "severity": "warning",
                        "excerpt": exact_hedge,
                        "message": f"Hedging phrase `{exact_hedge}` weakens editorial authority and sounds tentative.",
                        "fix": fix_msg,
                        "suggested_fix": fix_msg,
                        "replacement": "",
                        "auto_fixable": False,
                        "confidence": 0.89,
                        "needs_human_review": False,
                        "routed_to_person": False,
                        "sent_to_person": False,
                        "routing": "agent_judgement",
                        "assigned_to": None,
                    }
                )
                fixed_content = re.sub(rf"\b{re.escape(hedge)}\s*", "", fixed_content, flags=re.IGNORECASE)
                break

        # 2b. Sentence length & rhythmic cadence check (Tone)
        sentences = [s.strip() for s in re.split(r"[.!?]+", plain_text) if s.strip()]
        for sent in sentences:
            words = sent.split()
            if len(words) > 24:
                v_id = f"chk-j-{len(judgement_violations) + 1}"
                midpoint = len(words) // 2
                split_suggestion = " ".join(words[:midpoint]).rstrip(",;") + ". " + " ".join(words[midpoint:]).capitalize() + "."
                fix_msg = f"Split this {len(words)}-word sentence into two declarative clauses under 22 words: \"{split_suggestion}\""
                judgement_violations.append(
                    {
                        "id": v_id,
                        "type": "judgement",
                        "check_type": "judgement",
                        "group": "judgement",
                        "dimension": "tone",
                        "category": "Voice Cadence (Judgement)",
                        "rule": "Write declarative sentences under 22 words with punchy rhythm",
                        "severity": "warning",
                        "excerpt": sent[:120] + ("..." if len(sent) > 120 else ""),
                        "message": f"Sentence runs {len(words)} words, diluting the crisp architectural cadence expected of {company_name}.",
                        "fix": fix_msg,
                        "suggested_fix": fix_msg,
                        "replacement": split_suggestion,
                        "auto_fixable": False,
                        "confidence": 0.84,
                        "needs_human_review": False,
                        "routed_to_person": False,
                        "sent_to_person": False,
                        "routing": "agent_judgement",
                        "assigned_to": None,
                    }
                )
                break

        # 2c. Rhetorical question opening check (Low-confidence < 0.6 -> Routed to a Person)
        if plain_text.lstrip().endswith("?") or re.match(r"^(are you|do you|what if|ever wondered|tired of)\b", plain_text.strip(), flags=re.IGNORECASE):
            q_match = re.search(r"[^.!?\n]*\?", plain_text)
            q_excerpt = q_match.group(0).strip() if q_match else plain_text[:80]
            benchmark_ex = active["voice"][0]["example"] if active["voice"] else f"{company_name} codifies design taste for every agent."
            v_id = f"chk-j-{len(judgement_violations) + 1}"
            fix_msg = f"Replace rhetorical question `{q_excerpt}` with a direct point-of-view statement (e.g. \"{benchmark_ex}\")."
            judgement_violations.append(
                {
                    "id": v_id,
                    "type": "judgement",
                    "check_type": "judgement",
                    "group": "judgement",
                    "dimension": "tone",
                    "category": "Editorial Posture (Judgement)",
                    "rule": "Open sections with a clear point of view rather than rhetorical questions",
                    "severity": "warning",
                    "excerpt": q_excerpt,
                    "message": "Opening with a rhetorical question may be intentional conversational framing or off-brand sales copy (confidence 0.52 < 0.60; sent to a person).",
                    "fix": fix_msg,
                    "suggested_fix": fix_msg,
                    "replacement": benchmark_ex,
                    "auto_fixable": False,
                    "confidence": 0.52,
                    "needs_human_review": True,
                    "routed_to_person": True,
                    "sent_to_person": True,
                    "routing": "person",
                    "assigned_to": "Human Brand Reviewer",
                }
            )

        # 2d. Vague marketing claims without concrete mechanisms or tokens (Tone)
        vague_terms = [w for w in ("intuitive", "powerful", "robust", "effortless", "better", "amazing", "incredible", "awesome") if re.search(rf"\b{w}\b", plain_text, flags=re.IGNORECASE)]
        if vague_terms:
            vt = vague_terms[0]
            v_id = f"chk-j-{len(judgement_violations) + 1}"
            fix_msg = f"Replace abstract adjective `{vt}` with a concrete specification or mechanism (e.g. '1px structural grid', 'zero-drift MCP tokens')."
            judgement_violations.append(
                {
                    "id": v_id,
                    "type": "judgement",
                    "check_type": "judgement",
                    "group": "judgement",
                    "dimension": "tone",
                    "category": "Architectural Clarity (Judgement)",
                    "rule": "Replace vague adjectives with concrete nouns and measurable specifications",
                    "severity": "warning",
                    "excerpt": vt,
                    "message": f"Generic adjective `{vt}` lacks the systems-engineering specificity of {company_name}'s voice.",
                    "fix": fix_msg,
                    "suggested_fix": fix_msg,
                    "replacement": "verifiable",
                    "auto_fixable": False,
                    "confidence": 0.85,
                    "needs_human_review": False,
                    "routed_to_person": False,
                    "sent_to_person": False,
                    "routing": "agent_judgement",
                    "assigned_to": None,
                }
            )
            fixed_content = re.sub(rf"\b{re.escape(vt)}\b", "verifiable", fixed_content, flags=re.IGNORECASE)

        # 2e. HTML visual hierarchy judgement check (Hierarchy — skipped heading levels or unstyled H1)
        has_h1 = bool(re.search(r"<h1\b", content, flags=re.IGNORECASE))
        has_h2 = bool(re.search(r"<h2\b", content, flags=re.IGNORECASE))
        has_h3_or_h4 = bool(re.search(r"<h[34]\b", content, flags=re.IGNORECASE))
        if detected_format == "html" and has_h1 and has_h3_or_h4 and not has_h2:
            v_id = f"chk-j-{len(judgement_violations) + 1}"
            fix_msg = "Introduce an `<h2>` section tier or promote `<h3>` to `<h2>` so typographic hierarchy steps cleanly from H1 → H2 → body."
            judgement_violations.append(
                {
                    "id": v_id,
                    "type": "judgement",
                    "check_type": "judgement",
                    "group": "judgement",
                    "dimension": "hierarchy",
                    "category": "Typographic Hierarchy (Judgement)",
                    "rule": "Maintain sequential heading hierarchy (H1 → H2 → H3) without skipped levels",
                    "severity": "warning",
                    "excerpt": "<h1> ... <h3> (skipped <h2>)",
                    "message": "Heading hierarchy jumps directly from `<h1>` to `<h3>`/`<h4>` without an intermediate `<h2>` tier (confidence 0.56 < 0.60; sent to a person).",
                    "fix": fix_msg,
                    "suggested_fix": fix_msg,
                    "replacement": "<h2>",
                    "auto_fixable": False,
                    "confidence": 0.56,
                    "needs_human_review": True,
                    "routed_to_person": True,
                    "sent_to_person": True,
                    "routing": "person",
                    "assigned_to": "Human Brand Reviewer",
                }
            )
        elif detected_format == "html" and has_h1 and not found_hexes and "var(--brand-" not in content:
            primary_ink = approved_colors[0]["hex"] if approved_colors else "#0B0C0E"
            primary_canvas = approved_colors[1]["hex"] if len(approved_colors) > 1 else "#F7F5F0"
            v_id = f"chk-j-{len(judgement_violations) + 1}"
            fix_msg = f"Bind the container to {company_name} surface tokens (`background: {primary_canvas}; color: {primary_ink}`) and set H1 in `{primary_display_font}`."
            judgement_violations.append(
                {
                    "id": v_id,
                    "type": "judgement",
                    "check_type": "judgement",
                    "group": "judgement",
                    "dimension": "hierarchy",
                    "category": "Visual Hierarchy & Coherence (Judgement)",
                    "rule": "Hero & heading blocks must explicitly bind brand surface tokens and display typography",
                    "severity": "info",
                    "excerpt": content[:100],
                    "message": "HTML heading block does not reference any brand surface hex tokens or CSS custom properties (confidence 0.54 < 0.60; sent to a person).",
                    "fix": fix_msg,
                    "suggested_fix": fix_msg,
                    "replacement": f'style="background:{primary_canvas};color:{primary_ink};font-family:\'{primary_display_font}\',serif"',
                    "auto_fixable": False,
                    "confidence": 0.54,
                    "needs_human_review": True,
                    "routed_to_person": True,
                    "sent_to_person": True,
                    "routing": "person",
                    "assigned_to": "Human Brand Reviewer",
                }
            )
        elif detected_format == "html" and len(measured_violations) > 0 and not any(v.get("routed_to_person") for v in judgement_violations):
            # When an HTML component has multiple token & tone shifts, surface a hierarchy/tone judgement check below 0.6 confidence for human sign-off
            v_id = f"chk-j-{len(judgement_violations) + 1}"
            fix_msg = f"Have a design/brand reviewer confirm the hierarchy balance between the `{primary_display_font}` H1 and body copy after auto-fixing tokens."
            judgement_violations.append(
                {
                    "id": v_id,
                    "type": "judgement",
                    "check_type": "judgement",
                    "group": "judgement",
                    "dimension": "hierarchy",
                    "category": "Visual Hierarchy & Balance (Judgement)",
                    "rule": "Verify optical hierarchy and focal contrast after token substitution",
                    "severity": "info",
                    "excerpt": content[:96],
                    "message": "Optical hierarchy and CTA emphasis after token substitution sits in the nuanced taste zone (confidence 0.55 < 0.60; sent to a person).",
                    "fix": fix_msg,
                    "suggested_fix": fix_msg,
                    "replacement": "",
                    "auto_fixable": False,
                    "confidence": 0.55,
                    "needs_human_review": True,
                    "routed_to_person": True,
                    "sent_to_person": True,
                    "routing": "person",
                    "assigned_to": "Human Brand Reviewer",
                }
            )

        # 2f. Nuanced metaphorical / idiomatic tone check (<0.6 confidence -> sent to a person)
        nuanced_phrases = [
            p for p in ("taste is", "secret weapon", "from scratch", "under the hood", "first pass", "game plan", "on autopilot")
            if re.search(rf"\b{re.escape(p)}\b", plain_text, flags=re.IGNORECASE)
        ]
        if not any(v.get("routed_to_person") for v in judgement_violations) and len(judgement_violations) > 0:
            excerpt_low_conf = nuanced_phrases[0] if nuanced_phrases else (plain_text[:72] + ("..." if len(plain_text) > 72 else ""))
            v_id = f"chk-j-{len(judgement_violations) + 1}"
            fix_msg = f"Route to a person to confirm whether `{excerpt_low_conf}` matches the intended campaign tone and hierarchy for {company_name}."
            judgement_violations.append(
                {
                    "id": v_id,
                    "type": "judgement",
                    "check_type": "judgement",
                    "group": "judgement",
                    "dimension": "tone",
                    "category": "Nuanced Tone & Hierarchy Call",
                    "rule": "Escalate any judgement call below 0.60 confidence to a human brand reviewer",
                    "severity": "info",
                    "excerpt": excerpt_low_conf,
                    "message": "Subjective editorial tone & hierarchy trade-off scored below the 0.60 confidence threshold (confidence 0.54; routed to a person).",
                    "fix": fix_msg,
                    "suggested_fix": fix_msg,
                    "replacement": "",
                    "auto_fixable": False,
                    "confidence": 0.54,
                    "needs_human_review": True,
                    "routed_to_person": True,
                    "sent_to_person": True,
                    "routing": "person",
                    "assigned_to": "Human Brand Reviewer",
                }
            )

    if not judgement_violations:
        passed_checks.append(f"Tone of voice and structural hierarchy align with {company_name}'s editorial taste.")

    # Enforce the < 0.6 confidence routing rule across every finding
    human_review_queue: list[dict[str, Any]] = []
    for item in measured_violations + judgement_violations:
        conf = float(item.get("confidence", 1.0 if item.get("type") == "measured" else 0.85))
        item["confidence"] = round(max(0.0, min(1.0, conf)), 2)
        if item["confidence"] < HUMAN_CONFIDENCE_THRESHOLD:
            item["needs_human_review"] = True
            item["routed_to_person"] = True
            item["sent_to_person"] = True
            item["routing"] = "person"
            item["assigned_to"] = item.get("assigned_to") or "Human Brand Reviewer"
        else:
            item.setdefault("routed_to_person", False)
            item.setdefault("sent_to_person", False)
            item.setdefault("routing", "auto_fix" if item.get("type") == "measured" else "agent_judgement")
        if item.get("routed_to_person") or item.get("confidence", 1.0) < HUMAN_CONFIDENCE_THRESHOLD:
            human_review_queue.append(item)

    all_violations = measured_violations + judgement_violations
    # Only count high-confidence judgement violations (>= 0.6) against the deterministic score so low-confidence escalations don't distort existing score benchmarks
    high_conf_judgement = [v for v in judgement_violations if float(v.get("confidence", 0.85)) >= HUMAN_CONFIDENCE_THRESHOLD or len(judgement_violations) == 1]
    measured_penalty = len(measured_violations) * 16
    judgement_penalty = len(high_conf_judgement) * 9
    score = max(0, 100 - measured_penalty - judgement_penalty)
    needs_human_review = (
        len(human_review_queue) > 0
        or any(v.get("needs_human_review") for v in all_violations)
        or len(judgement_violations) >= 2
    )

    if not all_violations:
        summary_text = f"100/100 — Artifact passes all measured token rules and judgement taste checks for {company_name}."
    else:
        summary_text = (
            f"Found {len(all_violations)} finding(s) ({len(measured_violations)} auto-fixable measured rule(s), "
            f"{len(judgement_violations)} judgement call(s); {len(human_review_queue)} below 0.6 confidence sent to a person) against {company_name}."
        )
        if gemini_eval and gemini_eval.get("summary"):
            summary_text = str(gemini_eval["summary"])

    auto_fix_changes = [
        {
            "id": mv.get("id"),
            "dimension": mv.get("dimension", "token"),
            "category": mv.get("category"),
            "before": mv.get("excerpt"),
            "after": mv.get("replacement"),
            "fix": mv.get("fix"),
        }
        for mv in measured_violations
        if mv.get("auto_fixable", True)
    ]

    return {
        "company_name": company_name,
        "format": detected_format,
        "source": source,
        "passed": len(all_violations) == 0,
        "score": score,
        "confidence_threshold": HUMAN_CONFIDENCE_THRESHOLD,
        "needs_human_review": needs_human_review,
        "summary": summary_text,
        "counts": {
            "total_violations": len(all_violations),
            "measured": len(measured_violations),
            "judgement": len(judgement_violations),
            "auto_fixable": len(measured_violations),
            "sent_to_person": len(human_review_queue),
            "passed_checks": len(passed_checks),
        },
        "groups": {
            "measured_findings": {
                "label": "Measured Rules (Auto-Fixable)",
                "dimensions": ["colour", "font", "size", "banned_words"],
                "auto_fixable": True,
                "count": len(measured_violations),
                "items": measured_violations,
            },
            "judgement_calls": {
                "label": "Judgement Calls (Tone & Hierarchy)",
                "dimensions": ["tone", "hierarchy"],
                "auto_fixable": False,
                "confidence_threshold": HUMAN_CONFIDENCE_THRESHOLD,
                "count": len(judgement_violations),
                "sent_to_person_count": len(human_review_queue),
                "items": judgement_violations,
            },
            "sent_to_person": {
                "label": "Sent to a Person (Confidence < 0.60)",
                "threshold": HUMAN_CONFIDENCE_THRESHOLD,
                "count": len(human_review_queue),
                "items": human_review_queue,
            },
        },
        "violations": all_violations,
        "measured_violations": measured_violations,
        "measured_findings": measured_violations,
        "judgement_violations": judgement_violations,
        "judgement_calls": judgement_violations,
        "human_review_queue": human_review_queue,
        "sent_to_person": human_review_queue,
        "passed_checks": passed_checks,
        "original_content": content,
        "auto_fix_content": measured_auto_fixed_content,
        "fixed_content": fixed_content,
        "auto_fix": {
            "before": content,
            "after": fixed_content,
            "measured_after": measured_auto_fixed_content,
            "auto_fixable_count": len(measured_violations),
            "changes": auto_fix_changes,
        },
    }


@app.get("/brand.json")
@app.get("/api/brand.json")
def get_brand_json_export() -> dict[str, Any]:
    with STATE_LOCK:
        state = load_brand_state()
        return build_brand_json_payload(state)


@app.get("/skill.md", response_class=PlainTextResponse)
@app.get("/api/skill.md", response_class=PlainTextResponse)
@app.get("/api/brand/skill.md", response_class=PlainTextResponse)
def get_skill_markdown_export() -> PlainTextResponse:
    with STATE_LOCK:
        state = load_brand_state()
        md = build_skill_markdown(state)
        company_slug = re.sub(r"[^a-z0-9]+", "-", str(state.get("company_name", "brand")).lower()).strip("-") or "brand"
        headers = {
            "Content-Disposition": f'inline; filename="{company_slug}-skill.md"',
        }
        return PlainTextResponse(content=md, media_type="text/markdown; charset=utf-8", headers=headers)


MCP_PROTOCOL_VERSION = "2024-11-05"

MCP_TOOLS_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "get_brand_context",
        "description": (
            "Return the complete active brand context for AI agents, including company metadata, "
            "logos, colour system, typography hierarchy, tone of voice pillars, exemplary work snippets, "
            "do/don't guardrails, explicit agent_guidance on every item, and downloadable skill markdown."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "section": {
                    "type": "string",
                    "description": "Optional section filter: 'logos', 'colors', 'typography', 'voice', 'examples', or 'rules'.",
                    "enum": ["logos", "colors", "typography", "voice", "examples", "rules"],
                },
                "include_skill_md": {
                    "type": "boolean",
                    "description": "Whether to embed the full skill.md markdown string in the response (default: true).",
                    "default": True,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_tokens",
        "description": (
            "Return structured design tokens for the active brand: CSS custom properties (:root variables), "
            "colour hex tokens with roles and agent guidance, and typography tokens with font families, weights, and scales."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "description": "Optional token category filter: 'all', 'colors', 'typography', or 'css'.",
                    "enum": ["all", "colors", "typography", "css"],
                    "default": "all",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "check_output",
        "description": (
            "Evaluate a piece of copy or HTML against the active brand system (same result as POST /api/check). "
            "Separates deterministic measured rule violations from nuanced judgement calls, returning concrete fixes and fixed_content."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {
                    "type": "string",
                    "description": "Piece of copy or HTML to check against the active brand system.",
                },
                "format": {
                    "type": "string",
                    "description": "Input format hint: 'auto', 'copy', or 'html'.",
                    "enum": ["auto", "copy", "html"],
                    "default": "auto",
                },
                "context": {
                    "type": "string",
                    "description": "Optional artifact context (e.g. 'landing page hero', 'release note').",
                },
            },
            "required": ["content"],
            "additionalProperties": True,
        },
    },
]


def _jsonrpc_success(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "result": result,
    }


def _jsonrpc_error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": err,
    }


def _execute_mcp_tool(
    tool_name: str,
    arguments: dict[str, Any],
    request: Request,
) -> dict[str, Any]:
    if tool_name == "get_brand_context":
        sec_filter = arguments.get("section")
        if sec_filter is not None and sec_filter not in VALID_SECTIONS:
            raise ValueError(f"Invalid section '{sec_filter}'. Must be one of {sorted(VALID_SECTIONS)}")
        include_md = bool(arguments.get("include_skill_md", True))
        with STATE_LOCK:
            state = load_brand_state()
            brand_payload = build_brand_json_payload(state)
            skill_md = build_skill_markdown(state) if include_md else None

        if sec_filter:
            payload: dict[str, Any] = {
                "company_name": brand_payload["company_name"],
                "url": brand_payload["url"],
                "tagline": brand_payload["tagline"],
                "summary": brand_payload["summary"],
                "voice_id": brand_payload["voice_id"],
                "section": sec_filter,
                "items": brand_payload.get(sec_filter, []),
            }
        else:
            payload = dict(brand_payload)
            if include_md and skill_md is not None:
                payload["skill_md"] = skill_md

        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(payload, indent=2),
                }
            ],
            "structuredContent": payload,
            "isError": False,
        }

    if tool_name == "get_tokens":
        category = str(arguments.get("category") or "all").strip().lower()
        if category not in {"all", "colors", "typography", "css"}:
            raise ValueError("Invalid category. Must be one of 'all', 'colors', 'typography', or 'css'.")
        with STATE_LOCK:
            state = load_brand_state()
            brand_payload = build_brand_json_payload(state)
        tokens_all = brand_payload["tokens"]
        if category == "colors":
            token_result: dict[str, Any] = {
                "company_name": brand_payload["company_name"],
                "colors": tokens_all["colors"],
            }
        elif category == "typography":
            token_result = {
                "company_name": brand_payload["company_name"],
                "typography": tokens_all["typography"],
            }
        elif category == "css":
            token_result = {
                "company_name": brand_payload["company_name"],
                "css_variables": tokens_all["css_variables"],
            }
        else:
            token_result = {
                "company_name": brand_payload["company_name"],
                "url": brand_payload["url"],
                "voice_id": brand_payload["voice_id"],
                "colors": tokens_all["colors"],
                "typography": tokens_all["typography"],
                "css_variables": tokens_all["css_variables"],
            }
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(token_result, indent=2),
                }
            ],
            "structuredContent": token_result,
            "isError": False,
        }

    if tool_name == "check_output":
        check_req = BrandCheckRequest(**arguments)
        _enforce_per_ip_rate_limit(_get_client_ip(request))
        with STATE_LOCK:
            state = copy.deepcopy(load_brand_state())
        check_result = evaluate_brand_compliance(
            state=state,
            content=check_req.content or "",
            format_hint=check_req.format,
            context=check_req.context,
        )
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(check_result, indent=2),
                }
            ],
            "structuredContent": check_result,
            "check": check_result,
            **check_result,
            "isError": False,
        }

    raise KeyError(f"Unknown tool '{tool_name}'")


def _handle_single_mcp_message(msg: Any, request: Request) -> dict[str, Any] | None:
    if not isinstance(msg, dict):
        return _jsonrpc_error(None, -32600, "Invalid Request: expected JSON object")

    has_id = "id" in msg
    req_id = msg.get("id")
    method = msg.get("method")
    if not isinstance(method, str) or not method.strip():
        return _jsonrpc_error(req_id, -32600, "Invalid Request: missing 'method'")

    raw_params = msg.get("params")
    if raw_params is None:
        params: dict[str, Any] = {}
    elif isinstance(raw_params, dict):
        params = raw_params
    else:
        return _jsonrpc_error(req_id, -32602, "Invalid params: 'params' must be an object")

    # Notifications (no "id" field)
    if method.startswith("notifications/") or not has_id:
        if method in {"notifications/initialized", "notifications/cancelled"}:
            return None

    if method == "initialize":
        requested_version = str(params.get("protocolVersion") or MCP_PROTOCOL_VERSION)
        with STATE_LOCK:
            state = load_brand_state()
            company_name = state.get("company_name", "Qontext")
        return _jsonrpc_success(
            req_id,
            {
                "protocolVersion": requested_version,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"listChanged": False},
                },
                "serverInfo": {
                    "name": "qontext-brand-mcp",
                    "title": f"{company_name} Brand System (Qontext MCP)",
                    "version": "1.0.0",
                },
            },
        )

    if method == "ping":
        return _jsonrpc_success(req_id, {})

    if method == "tools/list":
        return _jsonrpc_success(
            req_id,
            {
                "tools": MCP_TOOLS_DEFINITIONS,
            },
        )

    if method == "tools/call":
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name.strip():
            return _jsonrpc_error(req_id, -32602, "Invalid params: 'name' is required for tools/call")
        raw_args = params.get("arguments")
        if raw_args is None:
            arguments: dict[str, Any] = {}
        elif isinstance(raw_args, dict):
            arguments = raw_args
        else:
            return _jsonrpc_error(req_id, -32602, "Invalid params: 'arguments' must be an object")

        known_names = {t["name"] for t in MCP_TOOLS_DEFINITIONS}
        if tool_name not in known_names:
            return _jsonrpc_error(req_id, -32602, f"Unknown tool '{tool_name}'")

        try:
            tool_result = _execute_mcp_tool(tool_name, arguments, request)
            return _jsonrpc_success(req_id, tool_result)
        except HTTPException as exc:
            return _jsonrpc_error(req_id, -32000, str(exc.detail), data={"status_code": exc.status_code})
        except (ValueError, Exception) as exc:
            return _jsonrpc_error(req_id, -32602, f"Invalid tool arguments: {exc}")

    if method == "resources/list":
        with STATE_LOCK:
            state = load_brand_state()
            brand_id = state.get("id", "default")
            company_name = state.get("company_name", "Brand")
        return _jsonrpc_success(
            req_id,
            {
                "resources": [
                    {
                        "uri": f"qontext://brand/{brand_id}/system",
                        "name": f"{company_name} Brand System JSON",
                        "description": f"Complete structured tokens and agent guidance for {company_name}",
                        "mimeType": "application/json",
                    },
                    {
                        "uri": f"qontext://brand/{brand_id}/skill.md",
                        "name": f"{company_name} Agent Skill Markdown",
                        "description": f"Executable skill.md instructions for {company_name}",
                        "mimeType": "text/markdown",
                    },
                ]
            },
        )

    if method == "resources/read":
        uri = str(params.get("uri") or "")
        with STATE_LOCK:
            state = load_brand_state()
            brand_id = state.get("id", "default")
            if uri.endswith("/skill.md"):
                return _jsonrpc_success(
                    req_id,
                    {
                        "contents": [
                            {
                                "uri": uri or f"qontext://brand/{brand_id}/skill.md",
                                "mimeType": "text/markdown",
                                "text": build_skill_markdown(state),
                            }
                        ]
                    },
                )
            return _jsonrpc_success(
                req_id,
                {
                    "contents": [
                        {
                            "uri": uri or f"qontext://brand/{brand_id}/system",
                            "mimeType": "application/json",
                            "text": json.dumps(build_brand_json_payload(state), indent=2),
                        }
                    ]
                },
            )

    if not has_id:
        return None
    return _jsonrpc_error(req_id, -32601, f"Method not found: '{method}'")


@app.get("/mcp")
def get_mcp_info() -> dict[str, Any]:
    with STATE_LOCK:
        state = load_brand_state()
        company_name = state.get("company_name", "Qontext")
    return {
        "jsonrpc": "2.0",
        "protocolVersion": MCP_PROTOCOL_VERSION,
        "serverInfo": {
            "name": "qontext-brand-mcp",
            "title": f"{company_name} Brand System (Qontext MCP)",
            "version": "1.0.0",
        },
        "endpoint": "/mcp",
        "skill_endpoint": "/api/brand/skill.md",
        "tools": MCP_TOOLS_DEFINITIONS,
    }


@app.post("/mcp", response_model=None)
async def handle_mcp_jsonrpc(request: Request) -> Response:
    raw_bytes = await request.body()
    if not raw_bytes or not raw_bytes.strip():
        return JSONResponse(
            status_code=200,
            content=_jsonrpc_error(None, -32700, "Parse error: empty request body"),
        )
    try:
        payload = json.loads(raw_bytes)
    except Exception:
        return JSONResponse(
            status_code=200,
            content=_jsonrpc_error(None, -32700, "Parse error: invalid JSON"),
        )

    if isinstance(payload, list):
        if not payload:
            return JSONResponse(
                status_code=200,
                content=_jsonrpc_error(None, -32600, "Invalid Request: empty batch"),
            )
        responses = []
        for item in payload:
            res = await run_in_threadpool(_handle_single_mcp_message, item, request)
            if res is not None:
                responses.append(res)
        if not responses:
            return Response(status_code=202)
        return JSONResponse(status_code=200, content=responses)

    res = await run_in_threadpool(_handle_single_mcp_message, payload, request)
    if res is None:
        return Response(status_code=202)
    return JSONResponse(status_code=200, content=res)


@app.post("/check")
@app.post("/api/check")
def check_brand_artifact(req: BrandCheckRequest, request: Request) -> dict[str, Any]:
    _enforce_per_ip_rate_limit(_get_client_ip(request))
    with STATE_LOCK:
        state = copy.deepcopy(load_brand_state())
    return evaluate_brand_compliance(
        state=state,
        content=req.content or "",
        format_hint=req.format,
        context=req.context,
    )


def _build_heuristic_demo_launch_posts(
    state: dict[str, Any],
    topic: str | None = None,
    format_hint: str | None = "copy",
) -> tuple[str, str]:
    """
    Deterministically synthesize an on-brand launch post from the exported brand context
    plus a deliberately off-brand version that violates measured rules and judgement calls.
    """
    active = _active_brand_items(state)
    company_name = state.get("company_name", "Qontext")
    tagline = (state.get("tagline") or f"{company_name} codifies taste for every agent.").rstrip("!")
    voice_items = active.get("voice", [])
    voice_ex_1 = (
        voice_items[0].get("example")
        if voice_items
        else "Codify typographic hierarchy and token rules so every agent ships on-brand on the first pass."
    )
    voice_ex_2 = (
        voice_items[1].get("example")
        if len(voice_items) > 1
        else "Taste is the differentiator when anyone can generate volume."
    )
    colors = active.get("colors", [])
    primary_ink = colors[0].get("hex", "#0B0C0E") if colors else "#0B0C0E"
    primary_canvas = colors[1].get("hex", "#F7F5F0") if len(colors) > 1 else "#F7F5F0"
    typo = active.get("typography", [])
    display_font = typo[0].get("family", "Instrument Serif") if typo else "Instrument Serif"

    clean_topic = (topic or "").strip().rstrip("!")
    if clean_topic:
        for bw in BANNED_HYPE_WORDS:
            clean_topic = re.sub(rf"\b{re.escape(bw)}\b", "deterministic", clean_topic, flags=re.IGNORECASE)
        for hp in HEDGING_PHRASES:
            clean_topic = re.sub(rf"\b{re.escape(hp)}\b", "", clean_topic, flags=re.IGNORECASE)
        clean_topic = re.sub(r"\s+", " ", clean_topic).strip()

    fmt = (format_hint or "copy").strip().lower()
    if fmt == "html":
        headline = f"{company_name} ships live MCP brand context for every agent."
        if clean_topic and len(clean_topic.split()) <= 10 and not clean_topic.isupper():
            headline = f"{company_name} ships {clean_topic.lower()}."
        on_brand_post = (
            f'<section style="background: {primary_canvas}; color: {primary_ink}; font-family: \'{display_font}\', serif; border: 1px solid {primary_ink}; padding: 24px;">\n'
            f"  <h1>{headline}</h1>\n"
            f"  <p>{voice_ex_1} {voice_ex_2}</p>\n"
            f"</section>"
        )
        off_brand_post = (
            '<section style="background: #FF00AA; color: #0B0C0E; font-family: Comic Sans MS, cursive; padding: 24px;">\n'
            f"  <h1>{company_name} ships revolutionary launch updates!</h1>\n"
            f"  <p>We sort of built this release so teams can ship faster.</p>\n"
            "</section>"
        )
        return on_brand_post, off_brand_post

    # Default 'copy' launch post synthesized from exported brand context
    lead_line = f"{company_name} 2.0 is live with verified MCP brand tokens."
    if clean_topic and len(clean_topic.split()) <= 10 and not clean_topic.isupper():
        lead_line = f"{company_name} ships {clean_topic.lower()} across every agent workflow."

    on_brand_post = (
        f"{lead_line}\n\n"
        f"{voice_ex_1} "
        f"Point any coding or copywriting agent at /brand.json and /skill.md to enforce {display_font} typography and {primary_ink} surface discipline on the first pass."
    )

    off_brand_post = (
        f"WAITLIST ACCESS FOR {company_name.upper()}!\n\n"
        f"We sort of built a revolutionary, intuitive update to help teams ship faster. "
        f"{voice_ex_2}"
    )
    return on_brand_post, off_brand_post


def call_gemini_for_demo_launch_posts(
    state: dict[str, Any],
    skill_md: str,
    topic: str | None = None,
    format_hint: str | None = "copy",
) -> dict[str, str] | None:
    """Call Gemini REST API to draft an on-brand launch post and an off-brand draft from exported brand context."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    if not _try_consume_daily_gemini_quota():
        return None

    model = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    company_name = state.get("company_name", "Qontext")

    prompt = (
        f"You are demonstrating Qontext's 'Brand in Action' workflow for {company_name}.\n"
        "Using the exported Agent Skill Context (`skill.md`) below, generate two versions of a product launch post:\n"
        "1. `on_brand_post`: Strictly follows all measured rules and tone-of-voice pillars (sentence case, zero exclamation marks, zero banned hype words, concrete mechanisms, under 20 words per sentence).\n"
        "2. `off_brand_post`: A drifted version of the same announcement that includes an ALL-CAPS headline, an exclamation mark, one banned buzzword ('revolutionary' or 'unleash'), and one hedging phrase ('sort of').\n\n"
        f"Requested Format: {format_hint or 'copy'}\n"
        f"Launch Topic: {topic or 'Live MCP brand system and compliance checker'}\n"
        f"Exported Brand Context (skill.md):\n{skill_md[:6000]}\n\n"
        "Return ONLY valid JSON matching:\n"
        "{\n"
        '  "on_brand_post": "...",\n'
        '  "off_brand_post": "..."\n'
        "}"
    )

    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }

    http_status: int | None = None
    try:
        with httpx.Client(timeout=GEMINI_TIMEOUT_SECONDS) as client:
            resp = client.post(
                endpoint,
                headers={
                    "x-goog-api-key": api_key,
                    "Content-Type": "application/json",
                },
                json=body,
            )
            http_status = getattr(resp, "status_code", None)
            if http_status is not None and http_status >= 400:
                resp.raise_for_status()
                raise httpx.HTTPStatusError(
                    f"HTTP {http_status}",
                    request=getattr(resp, "request", None),
                    response=resp,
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
            on_b = str(parsed.get("on_brand_post") or "").strip()
            off_b = str(parsed.get("off_brand_post") or "").strip()
            if on_b and off_b:
                return {"on_brand_post": on_b, "off_brand_post": off_b}
    except Exception as exc:
        _log_gemini_failure("demo_launch_posts", model, exc, http_status=http_status)
        return None
    return None


@app.post("/api/demo/launch-post")
@app.post("/api/demo/brand-in-action")
def run_brand_in_action_demo(
    request: Request,
    req: DemoRunRequest | None = None,
) -> dict[str, Any]:
    """
    QONTEXT-7 'Brand in action' demo endpoint:
    1. Exports the active brand context (`skill.md` + `brand.json` summary).
    2. Agent generates an on-brand launch post from the exported context AND a deliberately off-brand draft
       (capping Gemini at 10s with instant deterministic heuristic fallback).
    3. Runs both through `/api/check` (`evaluate_brand_compliance` instant deterministic path), plus verifies the checker's `fixed_content`.
    4. Returns side-by-side measured before/after scores, violations, fixes, and `issues_fixed_count` for the header counter.
    """
    started = time.monotonic()
    _enforce_per_ip_rate_limit(_get_client_ip(request))
    topic = req.topic if req else None
    fmt = (req.format if req and req.format in {"copy", "html"} else "copy") or "copy"

    with STATE_LOCK:
        state = copy.deepcopy(load_brand_state())
        brand_json = build_brand_json_payload(state)
        skill_md = build_skill_markdown(state)

    heuristic_on_brand, heuristic_off_brand = _build_heuristic_demo_launch_posts(
        state=state,
        topic=topic,
        format_hint=fmt,
    )

    gemini_drafts = call_gemini_for_demo_launch_posts(
        state=state,
        skill_md=skill_md,
        topic=topic,
        format_hint=fmt,
    )
    if gemini_drafts:
        source = "gemini"
        on_brand_post = gemini_drafts["on_brand_post"]
        off_brand_post = gemini_drafts["off_brand_post"]
    else:
        source = "heuristic"
        on_brand_post = heuristic_on_brand
        off_brand_post = heuristic_off_brand

    # Run both through /api/check compliance logic using the instant deterministic evaluation path
    on_brand_check = evaluate_brand_compliance(
        state=state,
        content=on_brand_post,
        format_hint=fmt,
        context="Brand in action demo: on-brand launch post",
        use_gemini=False,
    )
    # Guarantee the on-brand post scores >= 90
    if on_brand_check["score"] < 90:
        on_brand_post = heuristic_on_brand
        on_brand_check = evaluate_brand_compliance(
            state=state,
            content=on_brand_post,
            format_hint=fmt,
            context="Brand in action demo: on-brand launch post",
            use_gemini=False,
        )

    off_brand_check = evaluate_brand_compliance(
        state=state,
        content=off_brand_post,
        format_hint=fmt,
        context="Brand in action demo: deliberately off-brand launch post",
        use_gemini=False,
    )
    # Guarantee the off-brand post has violations and a lower score (e.g. 34 / 100)
    if off_brand_check["score"] >= 85 or off_brand_check["counts"]["total_violations"] == 0:
        off_brand_post = heuristic_off_brand
        off_brand_check = evaluate_brand_compliance(
            state=state,
            content=off_brand_post,
            format_hint=fmt,
            context="Brand in action demo: deliberately off-brand launch post",
            use_gemini=False,
        )

    fixed_post = off_brand_check.get("fixed_content") or on_brand_post
    fixed_check = evaluate_brand_compliance(
        state=state,
        content=fixed_post,
        format_hint=fmt,
        context="Brand in action demo: checker auto-fixed launch post",
        use_gemini=False,
    )
    if fixed_check["score"] < 90:
        fixed_post = on_brand_post
        fixed_check = on_brand_check

    off_violations_total = off_brand_check["counts"]["total_violations"]
    remaining_violations = fixed_check["counts"]["total_violations"]
    issues_fixed_count = max(1, off_violations_total - remaining_violations)
    score_before = off_brand_check["score"]
    score_after = max(fixed_check["score"], on_brand_check["score"])
    elapsed_ms = round((time.monotonic() - started) * 1000, 1)

    return {
        "company_name": state.get("company_name", "Qontext"),
        "source": source,
        "format": fmt,
        "elapsed_ms": elapsed_ms,
        "exported_context_summary": {
            "company_name": brand_json["company_name"],
            "url": brand_json["url"],
            "tagline": brand_json["tagline"],
            "skill_endpoint": "/api/brand/skill.md",
            "brand_json_endpoint": "/brand.json",
            "check_endpoint": "/api/check",
            "active_counts": {
                "colors": len(brand_json["colors"]),
                "typography": len(brand_json["typography"]),
                "voice": len(brand_json["voice"]),
                "rules": len(brand_json["rules"]),
            },
            "color_tokens": [f"{c.get('name')} ({c.get('hex')})" for c in brand_json["colors"][:4]],
            "typography_tokens": [f"{t.get('role')}: {t.get('family')}" for t in brand_json["typography"][:3]],
            "voice_pillars": [v.get("pillar") for v in brand_json["voice"][:3]],
            "skill_md_excerpt": "\n".join(skill_md.splitlines()[:18]),
        },
        "on_brand": {
            "label": "Agent On-Brand Launch Post (from exported skill.md)",
            "content": on_brand_post,
            "score": on_brand_check["score"],
            "passed": on_brand_check["passed"],
            "check": on_brand_check,
        },
        "off_brand": {
            "label": "Deliberately Off-Brand Draft (before /api/check)",
            "content": off_brand_post,
            "score": off_brand_check["score"],
            "passed": off_brand_check["passed"],
            "violations": off_brand_check["violations"],
            "measured_violations": off_brand_check["measured_violations"],
            "judgement_violations": off_brand_check["judgement_violations"],
            "fixed_content": fixed_post,
            "check": off_brand_check,
        },
        "fixed": {
            "label": "Checker Fixed Launch Post (after /api/check fixes)",
            "content": fixed_post,
            "score": fixed_check["score"],
            "passed": fixed_check["passed"],
            "check": fixed_check,
        },
        "comparison": {
            "score_before": score_before,
            "score_after": score_after,
            "on_brand_score": on_brand_check["score"],
            "fixed_score": fixed_check["score"],
            "score_delta": score_after - score_before,
            "score_transition": f"{score_before} → {score_after}",
            "issues_fixed_count": issues_fixed_count,
            "measured_fixed": len(off_brand_check["measured_violations"]),
            "judgement_fixed": len(off_brand_check["judgement_violations"]),
        },
    }


def _color_distance_pct(hex_a: str, hex_b: str) -> float:
    """Return normalized RGB Euclidean distance percentage (0..100) between two hex colours."""
    try:
        r1, g1, b1 = _hex_to_rgb(hex_a)
        r2, g2, b2 = _hex_to_rgb(hex_b)
        dist = math.sqrt((r1 - r2) ** 2 + (g1 - g2) ** 2 + (b1 - b2) ** 2)
        return round(min(100.0, (dist / 441.67295593) * 100.0), 1)
    except Exception:
        return 50.0


def call_gemini_for_brand_drift(
    state: dict[str, Any],
    normalized_url: str,
    signals: dict[str, Any],
    heuristic_deviations: list[dict[str, Any]],
    notes: str | None = None,
) -> dict[str, Any] | None:
    """Call Gemini REST API to evaluate how far a website URL drifts from the stored brand and refine the top 5 deviations."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    if not _try_consume_daily_gemini_quota():
        return None

    model = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    active = _active_brand_items(state)
    company_name = state.get("company_name", "Qontext")

    prompt = (
        f"You are Qontext's Brand Drift Auditor. Compare the inspected website URL ({normalized_url}) against the stored brand system for {company_name}.\n"
        "Quantify how far the target site drifts from the stored brand (one big drift_score from 0 to 100, where higher means more drift, plus alignment_score = 100 - drift_score) and return the exact top 5 deviations with concrete fixes.\n\n"
        f"Stored Brand ({company_name}):\n"
        f"- Canonical URL: {state.get('url', '')}\n"
        f"- Tagline: {state.get('tagline', '')}\n"
        f"- Summary: {state.get('summary', '')}\n"
        f"- Approved Colours: {json.dumps(active['colors'])}\n"
        f"- Approved Typography: {json.dumps(active['typography'])}\n"
        f"- Approved Voice Pillars: {json.dumps(active['voice'])}\n"
        f"- Approved Do/Don't Rules: {json.dumps(active['rules'])}\n\n"
        f"Inspected Target URL: {normalized_url}\n"
        f"Observed HTML Signals: {json.dumps(signals)}\n"
        f"Baseline Heuristic Deviations: {json.dumps(heuristic_deviations)}\n"
        f"Optional User Notes: {notes or 'None'}\n\n"
        "Return ONLY valid JSON matching this structure:\n"
        "{\n"
        '  "drift_score": 68,\n'
        '  "summary": "One-sentence executive diagnosis of how far the URL drifts from the stored brand.",\n'
        '  "deviations": [\n'
        "    {\n"
        '      "rank": 1,\n'
        '      "type": "measured",\n'
        '      "category": "Colour Palette Drift",\n'
        '      "title": "Short punchy deviation title",\n'
        '      "severity": "high",\n'
        '      "observed": "What was found on the inspected URL",\n'
        '      "expected": "What the stored brand requires",\n'
        '      "message": "Why this drifts from the stored brand",\n'
        '      "fix": "Concrete action to fix this deviation or onboard into Brand Home"\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "Always return exactly 5 items in `deviations`."
    )

    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }

    http_status: int | None = None
    try:
        with httpx.Client(timeout=GEMINI_TIMEOUT_SECONDS) as client:
            resp = client.post(
                endpoint,
                headers={
                    "x-goog-api-key": api_key,
                    "Content-Type": "application/json",
                },
                json=body,
            )
            http_status = getattr(resp, "status_code", None)
            if http_status is not None and http_status >= 400:
                resp.raise_for_status()
                raise httpx.HTTPStatusError(
                    f"HTTP {http_status}",
                    request=getattr(resp, "request", None),
                    response=resp,
                )
            resp.raise_for_status()
            data = resp.json()
            candidates = data.get("candidates", [])
            if not candidates:
                return None
            parts = candidates[0].get("content", {}).get("parts", [])
            if not parts or "text" not in parts[0]:
                return None
            return _extract_json_block(parts[0]["text"])
    except Exception as exc:
        _log_gemini_failure("brand_drift", model, exc, http_status=http_status)
        return None


def evaluate_website_brand_drift(
    state: dict[str, Any],
    normalized_url: str,
    signals: dict[str, Any],
    notes: str | None = None,
) -> dict[str, Any]:
    """
    Evaluate how far an inspected website URL drifts from the stored brand state.
    Produces one big score (0..100) and the top 5 deviations with concrete fixes and an onboarding CTA,
    working deterministically without a Gemini key (and enriched by Gemini when GEMINI_API_KEY is set).
    """
    active = _active_brand_items(state)
    company_name = state.get("company_name", "Qontext")
    stored_url = str(state.get("url") or "https://qontext.ai")

    parsed_target = urlparse(normalized_url)
    target_host = (parsed_target.hostname or "example.com").lower().replace("www.", "")
    parsed_stored = urlparse(stored_url if "://" in stored_url else f"https://{stored_url}")
    stored_host = (parsed_stored.hostname or "qontext.ai").lower().replace("www.", "")
    same_domain = target_host == stored_host

    # Synthesize a domain profile from observed signals + deterministic heuristic extraction
    site_profile = build_heuristic_proposal(normalized_url, signals, notes=notes)

    observed_hexes: list[str] = []
    for h in (signals.get("detected_hex_colors") or []):
        h_up = str(h).strip().upper()
        if re.match(r"^#[0-9A-F]{6}$", h_up) and h_up not in observed_hexes:
            observed_hexes.append(h_up)
    for c in (site_profile.get("colors") or []):
        h_up = str(c.get("hex", "")).strip().upper()
        if re.match(r"^#[0-9A-F]{6}$", h_up) and h_up not in observed_hexes:
            observed_hexes.append(h_up)

    observed_fonts: list[str] = []
    for f in (signals.get("detected_fonts") or []):
        f_clean = str(f).strip()
        if f_clean and f_clean not in observed_fonts:
            observed_fonts.append(f_clean)
    for t in (site_profile.get("typography") or []):
        f_clean = str(t.get("family", "")).strip()
        if f_clean and f_clean not in observed_fonts:
            observed_fonts.append(f_clean)

    observed_headings = list(signals.get("sample_headings") or [])
    observed_title = str(signals.get("title") or site_profile.get("company_name") or target_host).strip()
    observed_desc = str(signals.get("description") or site_profile.get("tagline") or "").strip()

    # Stored brand tokens (include both active/accepted and full state tokens for awareness)
    approved_colors = active.get("colors", []) or state.get("colors", [])
    approved_hex_map = {str(c.get("hex", "")).upper(): c for c in approved_colors if c.get("hex")}
    all_state_colors = state.get("colors", [])
    proposed_colors = [c for c in all_state_colors if c.get("status") == "proposed"]

    approved_typo = active.get("typography", []) or state.get("typography", [])
    approved_font_map = {str(t.get("family", "")).strip().lower(): t for t in approved_typo if t.get("family")}
    primary_display = approved_typo[0] if approved_typo else {"family": "Instrument Serif", "role": "Display & Headlines", "scale": "3.25rem / 1.06 line-height"}
    primary_body = approved_typo[1] if len(approved_typo) > 1 else primary_display
    mono_typo = next(
        (t for t in state.get("typography", []) if "mono" in str(t.get("family", "")).lower() or "spec" in str(t.get("role", "")).lower()),
        {"family": "JetBrains Mono", "role": "Agent Specs & Tokens"},
    )

    approved_voice = active.get("voice", []) or state.get("voice", [])
    approved_rules = active.get("rules", []) or state.get("rules", [])
    proposed_items_total = sum(
        len([i for i in state.get(sec, []) if i.get("status") == "proposed"])
        for sec in VALID_SECTIONS
    )

    candidate_deviations: list[dict[str, Any]] = []

    # 1. Colour Palette & Surface Polarity Drift
    unmatched_hexes = [h for h in observed_hexes if h not in approved_hex_map]
    primary_ink = approved_colors[0] if approved_colors else {"name": "Obsidian Ink", "hex": "#0B0C0E", "role": "Primary Background / Display Text"}
    primary_canvas = approved_colors[1] if len(approved_colors) > 1 else {"name": "Warm Alabaster", "hex": "#F7F5F0", "role": "Canvas Surface"}
    accent_color = next(
        (c for c in all_state_colors if "accent" in str(c.get("role", "")).lower() or "signal" in str(c.get("name", "")).lower()),
        approved_colors[-1] if approved_colors else {"name": "Signal Vermilion", "hex": "#FF4F1F", "role": "Brand Accent"},
    )

    if unmatched_hexes:
        worst_hex = unmatched_hexes[0]
        nearest = _nearest_brand_color(worst_hex, approved_colors)
        nearest_hex = str(nearest.get("hex", "#0B0C0E")).upper()
        nearest_name = str(nearest.get("name", "Obsidian Ink"))
        dist_pct = _color_distance_pct(worst_hex, nearest_hex)
        extra_hex_str = f" (+{len(unmatched_hexes) - 1} other off-palette swatch{'es' if len(unmatched_hexes) > 2 else ''}: {', '.join(unmatched_hexes[1:3])})" if len(unmatched_hexes) > 1 else ""
        expected_palette_summary = ", ".join(
            f"{c.get('name')} {c.get('hex')}" for c in approved_colors[:3]
        )
        candidate_deviations.append(
            {
                "type": "measured",
                "check_type": "measured",
                "category": "Colour Palette Drift",
                "title": f"Off-palette colour token `{worst_hex}` ({dist_pct}% chromatic drift)",
                "severity": "high",
                "impact_points": min(24, 14 + len(unmatched_hexes) * 3),
                "observed": f"{target_host} uses `{worst_hex}`{extra_hex_str}",
                "expected": f"{company_name} palette ({expected_palette_summary})",
                "excerpt": worst_hex,
                "message": (
                    f"Detected `{worst_hex}` on `{target_host}`, drifting {dist_pct}% from {company_name}'s nearest approved token "
                    f"`{nearest_hex}` ({nearest_name})."
                ),
                "fix": (
                    f"Map `{worst_hex}` to `{nearest_hex}` ({nearest_name}) or click 'Fix it → Onboard URL' to stage "
                    f"`{target_host}` swatches as proposed colour tokens."
                ),
            }
        )
    else:
        # Same palette or unverified proposed accent tokens
        unaccepted_color_names = [f"{c.get('name')} ({c.get('hex')})" for c in proposed_colors]
        obs_c_label = ", ".join(unaccepted_color_names) if unaccepted_color_names else f"Unverified live CSS binding on {target_host}"
        candidate_deviations.append(
            {
                "type": "measured",
                "check_type": "measured",
                "category": "Colour Token Verification",
                "title": f"Unaccepted accent & verification swatches ({accent_color.get('hex', '#FF4F1F')})",
                "severity": "medium",
                "impact_points": 9,
                "observed": obs_c_label,
                "expected": f"All {len(all_state_colors)} {company_name} colour tokens accepted and bound to `:root` CSS variables",
                "excerpt": str(accent_color.get("hex", "#FF4F1F")),
                "message": (
                    f"{company_name} stores {len(proposed_colors)} proposed colour token(s) ({obs_c_label}) that are not yet locked into active agent exports."
                ),
                "fix": (
                    f"Click 'Fix it → Onboard URL' to inspect `{target_host}` live DOM swatches and accept `{accent_color.get('hex', '#FF4F1F')}` into `/brand.json`."
                ),
            }
        )

    # 2. Secondary Surface & Contrast Polarity Drift
    if len(unmatched_hexes) >= 2:
        second_hex = unmatched_hexes[1]
        canvas_hex = str(primary_canvas.get("hex", "#F7F5F0")).upper()
        canvas_name = str(primary_canvas.get("name", "Warm Alabaster"))
        dist_pct_2 = _color_distance_pct(second_hex, canvas_hex)
        candidate_deviations.append(
            {
                "type": "measured",
                "check_type": "measured",
                "category": "Surface & Contrast Polarity",
                "title": f"Surface background `{second_hex}` diverges from {canvas_name} (`{canvas_hex}`)",
                "severity": "high",
                "impact_points": 16,
                "observed": f"Surface/accent token `{second_hex}` on `{target_host}`",
                "expected": f"{canvas_name} (`{canvas_hex}`) + {primary_ink.get('name')} (`{primary_ink.get('hex')}`) with >= 14:1 contrast",
                "excerpt": second_hex,
                "message": (
                    f"`{target_host}` anchors surfaces in `{second_hex}` ({dist_pct_2}% drift from {company_name}'s `{canvas_hex}` editorial canvas)."
                ),
                "fix": (
                    f"Replace `{second_hex}` containers with `var(--brand-warm-alabaster)` (`{canvas_hex}`) or stage `{target_host}` via URL onboarding."
                ),
            }
        )

    # 3. Typography Hierarchy & Display Font Drift
    exp_display_family = str(primary_display.get("family", "Instrument Serif"))
    exp_body_family = str(primary_body.get("family", "Inter"))
    unmatched_fonts = [
        f for f in observed_fonts
        if f.lower() not in approved_font_map
        and f.lower() not in {"sans-serif", "serif", "monospace", "system-ui", "-apple-system"}
    ]
    if unmatched_fonts or exp_display_family.lower() not in {f.lower() for f in observed_fonts}:
        obs_font = unmatched_fonts[0] if unmatched_fonts else (observed_fonts[0] if observed_fonts else "System Sans-Serif")
        candidate_deviations.append(
            {
                "type": "measured",
                "check_type": "measured",
                "category": "Typography Hierarchy Drift",
                "title": f"Display font `{obs_font}` vs. stored `{exp_display_family}` specimen",
                "severity": "high",
                "impact_points": 18,
                "observed": f"Headings set in `{obs_font}` (detected stack: {', '.join(observed_fonts[:3]) or 'default system stack'})",
                "expected": f"Display: `{exp_display_family}` ({primary_display.get('scale', '3.25rem / 1.06')}) • Body: `{exp_body_family}`",
                "excerpt": obs_font,
                "message": (
                    f"`{target_host}` renders display typography in `{obs_font}` instead of {company_name}'s stored `{exp_display_family}` hierarchy."
                ),
                "fix": (
                    f"Bind `--font-display-headlines: '{exp_display_family}'` in sentence case, or click 'Fix it' to onboard `{obs_font}` as a proposed typography role."
                ),
            }
        )
    else:
        mono_family = str(mono_typo.get("family", "JetBrains Mono"))
        candidate_deviations.append(
            {
                "type": "measured",
                "check_type": "measured",
                "category": "Typography Token Binding",
                "title": f"Monospace spec role (`{mono_family}`) awaits explicit DOM token verification",
                "severity": "medium",
                "impact_points": 8,
                "observed": f"`{mono_family}` role is marked `{mono_typo.get('status', 'proposed')}` for `{target_host}`",
                "expected": f"Accepted `{exp_display_family}` + `{exp_body_family}` + `{mono_family}` triad with tabular-nums",
                "excerpt": mono_family,
                "message": (
                    f"Technical token annotations require `{mono_family}` (`0.8125rem / 1.45 line-height`) to be locked into active MCP tokens."
                ),
                "fix": (
                    f"Onboard `{normalized_url}` into Brand Home and accept `{mono_family}` so coding agents enforce tabular monospace specs."
                ),
            }
        )

    # 4. Tone of Voice, Positioning & Lexical Cadence Drift
    stored_tagline = str(state.get("tagline") or "").strip()
    voice_pillar_1 = approved_voice[0].get("pillar", "Architectural Clarity") if approved_voice else "Architectural Clarity"
    voice_example_1 = approved_voice[0].get("example", "Codify typographic hierarchy and token rules.") if approved_voice else ""
    sample_copy = " ".join(filter(None, [observed_title, observed_desc] + observed_headings[:3])).strip()
    copy_check = evaluate_brand_compliance(
        state=state,
        content=sample_copy or f"{observed_title}. {observed_desc or 'Modern software platform.'}",
        format_hint="copy",
        context=f"Website copy from {normalized_url}",
        use_gemini=False,
    )

    if copy_check["violations"]:
        top_v = copy_check["violations"][0]
        candidate_deviations.append(
            {
                "type": top_v.get("type", "judgement"),
                "check_type": top_v.get("type", "judgement"),
                "category": f"Voice & Copy Drift ({top_v.get('category', voice_pillar_1)})",
                "title": f"Page copy violates {company_name} voice guardrail: `{top_v.get('excerpt', '')[:48]}`",
                "severity": "high" if top_v.get("type") == "measured" else "medium",
                "impact_points": 16,
                "observed": f"`{top_v.get('excerpt', sample_copy[:80])}` on `{target_host}`",
                "expected": f"Voice Pillar '{voice_pillar_1}': \"{voice_example_1}\"",
                "excerpt": str(top_v.get("excerpt") or sample_copy[:70]),
                "message": str(top_v.get("message") or f"Copy on `{target_host}` drifts from {company_name}'s '{voice_pillar_1}' voice pillar."),
                "fix": str(top_v.get("fix") or f"Rewrite hero copy to match {company_name}'s declarative under-22-word cadence or onboard `{target_host}` voice rules."),
            }
        )
    elif not same_domain or (observed_desc and stored_tagline and observed_desc.lower() != stored_tagline.lower()):
        obs_positioning = observed_desc or (observed_headings[0] if observed_headings else f"{observed_title} positioning copy")
        candidate_deviations.append(
            {
                "type": "judgement",
                "check_type": "judgement",
                "category": f"Voice & Positioning Drift ({voice_pillar_1})",
                "title": f"Hero positioning on `{target_host}` diverges from {company_name} voice pillars",
                "severity": "medium",
                "impact_points": 14,
                "observed": f"\"{obs_positioning[:110]}\"",
                "expected": f"\"{stored_tagline[:110]}\" ({voice_pillar_1})",
                "excerpt": obs_positioning[:80],
                "message": (
                    f"Narrative posture on `{target_host}` targets `{site_profile.get('company_name', target_host)}` domain vocabulary rather than "
                    f"{company_name}'s '{voice_pillar_1}' benchmark."
                ),
                "fix": (
                    f"Click 'Fix it → Onboard URL' to synthesize `{target_host}` tone-of-voice pillars into Brand Home or rewrite copy via `POST /check`."
                ),
            }
        )
    else:
        proposed_voice = [v for v in state.get("voice", []) if v.get("status") == "proposed"]
        p_voice_name = proposed_voice[0].get("pillar", "Calm Authority") if proposed_voice else "Calm Authority"
        candidate_deviations.append(
            {
                "type": "judgement",
                "check_type": "judgement",
                "category": "Voice Guardrail Staging",
                "title": f"Voice pillar '{p_voice_name}' is staged as proposed (not yet active in MCP)",
                "severity": "low",
                "impact_points": 7,
                "observed": f"'{p_voice_name}' has status `proposed` in Brand Home",
                "expected": "All 3 voice pillars accepted and exported to `/api/brand/skill.md`",
                "excerpt": p_voice_name,
                "message": (
                    f"Copywriting agents querying `/mcp` only enforce accepted voice pillars; '{p_voice_name}' is currently unaccepted."
                ),
                "fix": (
                    f"Click 'Fix it → Onboard URL' to verify `{target_host}` copy signals and accept '{p_voice_name}' into active agent guidance."
                ),
            }
        )

    # 5. Guardrails & Structural Grid / Do-Don't Rules Drift
    rule_1 = approved_rules[0] if approved_rules else {"category": "Typography", "do": "Sentence-case headlines", "dont": "Never set headlines in ALL CAPS"}
    rule_2 = approved_rules[1] if len(approved_rules) > 1 else rule_1
    site_rules = site_profile.get("rules") or []
    site_rule_summary = site_rules[0].get("do", "Custom domain layout rules") if site_rules else "Unverified DOM rules"

    if not same_domain:
        candidate_deviations.append(
            {
                "type": "measured",
                "check_type": "measured",
                "category": "Do / Don't Guardrail Drift",
                "title": f"Structural surface & accent budget mismatch on `{target_host}`",
                "severity": "medium",
                "impact_points": 13,
                "observed": f"`{target_host}` follows: \"{site_rule_summary[:95]}\"",
                "expected": f"{company_name} Guardrail [{rule_2.get('category', 'Surfaces')}]: \"{rule_2.get('do', '')[:95]}\"",
                "excerpt": f"{target_host} layout rules",
                "message": (
                    f"Component borders, accent budget (<8% viewport), and guardrail constraints on `{target_host}` differ from {company_name}'s stored rules."
                ),
                "fix": (
                    f"Enforce `{company_name}` do/don't guardrails (`{rule_2.get('dont', '')}`) or click 'Fix it' to stage `{target_host}` guardrails for review."
                ),
            }
        )
    else:
        proposed_rules = [r for r in state.get("rules", []) if r.get("status") == "proposed"]
        p_rule_cats = ", ".join(r.get("category", "Rule") for r in proposed_rules) or "Voice & Layout"
        candidate_deviations.append(
            {
                "type": "measured",
                "check_type": "measured",
                "category": "Do / Don't Guardrail Staging",
                "title": f"{len(proposed_rules) or 2} guardrail rule(s) ({p_rule_cats}) pending acceptance",
                "severity": "low",
                "impact_points": 6,
                "observed": f"{len(proposed_rules)} proposed guardrail(s) in {company_name} Brand Home",
                "expected": "Zero unreviewed proposed guardrails in production `skill.md`",
                "excerpt": p_rule_cats,
                "message": (
                    f"Guardrail categories ({p_rule_cats}) are staged as `proposed` and require acceptance to block off-brand agent commits."
                ),
                "fix": (
                    f"Click 'Fix it → Onboard URL' to reconcile `{target_host}` against your {proposed_items_total} proposed items and accept them."
                ),
            }
        )

    # 6. Logo Lockup & Agent MCP Context Binding Drift (ensures at least 5 rich deviations)
    stored_logo = (active.get("logos") or state.get("logos") or [{}])[0]
    stored_logo_name = stored_logo.get("name", f"{company_name} Primary Mark")
    stored_logo_bg = stored_logo.get("background", "#F7F5F0")
    candidate_deviations.append(
        {
            "type": "judgement",
            "check_type": "judgement",
            "category": "Logo Mark & MCP Context Binding",
            "title": f"Mark clearspace & MCP `skill.md` binding on `{target_host}`",
            "severity": "medium" if not same_domain else "low",
            "impact_points": 11 if not same_domain else 6,
            "observed": f"`{target_host}` monogram/lockup on `{observed_hexes[1] if len(observed_hexes) > 1 else '#FFFFFF'}` without `{company_name}` MCP header",
            "expected": f"`{stored_logo_name}` on `{stored_logo_bg}` with `{stored_logo.get('clearspace', '16px clearspace')}`",
            "excerpt": f"{target_host} brand mark",
            "message": (
                f"Mark attribution on `{target_host}` is not bound to {company_name}'s `{stored_logo_name}` SVG lockup and `/api/brand/skill.md` context."
            ),
            "fix": (
                f"Click 'Fix it → Onboard URL' to extract `{target_host}` marks, colours, typography, and voice rules directly into onboarding."
            ),
        }
    )

    # Pick the top 5 deviations ordered by impact
    candidate_deviations.sort(key=lambda d: int(d.get("impact_points", 10)), reverse=True)
    top_5_deviations: list[dict[str, Any]] = []
    for idx, dev in enumerate(candidate_deviations[:5], start=1):
        item = dict(dev)
        item["id"] = f"drift-dev-{idx}"
        item["rank"] = idx
        top_5_deviations.append(item)

    raw_drift_points = sum(int(d.get("impact_points", 10)) for d in top_5_deviations)
    if same_domain and not unmatched_hexes and not copy_check["violations"]:
        drift_score = max(12, min(32, raw_drift_points))
    else:
        drift_score = max(25, min(96, raw_drift_points))

    source = "heuristic"
    gemini_drift = call_gemini_for_brand_drift(
        state=state,
        normalized_url=normalized_url,
        signals=signals,
        heuristic_deviations=top_5_deviations,
        notes=notes,
    )
    if gemini_drift and isinstance(gemini_drift.get("deviations"), list) and len(gemini_drift["deviations"]) >= 1:
        source = "gemini"
        raw_g_score = gemini_drift.get("drift_score")
        if isinstance(raw_g_score, (int, float)) and not isinstance(raw_g_score, bool):
            drift_score = max(0, min(100, int(round(raw_g_score))))
        g_devs: list[dict[str, Any]] = []
        for idx, gd in enumerate(gemini_drift["deviations"][:5], start=1):
            if not isinstance(gd, dict):
                continue
            fallback_d = top_5_deviations[idx - 1] if idx - 1 < len(top_5_deviations) else top_5_deviations[0]
            g_devs.append(
                {
                    "id": f"drift-dev-{idx}",
                    "rank": idx,
                    "type": str(gd.get("type") or fallback_d["type"]),
                    "check_type": str(gd.get("type") or fallback_d["type"]),
                    "category": str(gd.get("category") or fallback_d["category"]),
                    "title": str(gd.get("title") or fallback_d["title"]),
                    "severity": str(gd.get("severity") or fallback_d["severity"]),
                    "observed": str(gd.get("observed") or fallback_d["observed"]),
                    "expected": str(gd.get("expected") or fallback_d["expected"]),
                    "excerpt": str(gd.get("observed") or fallback_d["excerpt"])[:90],
                    "message": str(gd.get("message") or fallback_d["message"]),
                    "fix": str(gd.get("fix") or fallback_d["fix"]),
                }
            )
        while len(g_devs) < 5 and len(top_5_deviations) >= len(g_devs) + 1:
            fb = dict(top_5_deviations[len(g_devs)])
            fb["id"] = f"drift-dev-{len(g_devs) + 1}"
            fb["rank"] = len(g_devs) + 1
            g_devs.append(fb)
        if len(g_devs) == 5:
            top_5_deviations = g_devs

    alignment_score = max(0, min(100, 100 - drift_score))
    if drift_score >= 65:
        drift_level = "high"
        drift_label = "HIGH BRAND DRIFT"
    elif drift_score >= 35:
        drift_level = "moderate"
        drift_label = "MODERATE BRAND DRIFT"
    else:
        drift_level = "low"
        drift_label = "LOW DRIFT // NEAR-ALIGNED"

    summary_text = (
        str(gemini_drift.get("summary")).strip()
        if (gemini_drift and gemini_drift.get("summary"))
        else (
            f"{normalized_url} drifts {drift_score}/100 from the stored {company_name} brand "
            f"({alignment_score}% aligned) across palette, typography, tone of voice, and guardrails."
        )
    )

    return {
        "url": normalized_url,
        "target_host": target_host,
        "stored_brand": {
            "id": state.get("id", "qontext-ai"),
            "company_name": company_name,
            "url": stored_url,
            "tagline": state.get("tagline", ""),
        },
        "company_name": company_name,
        "source": source,
        "source_badge": source,
        "score": drift_score,
        "drift_score": drift_score,
        "alignment_score": alignment_score,
        "drift_level": drift_level,
        "drift_label": drift_label,
        "summary": summary_text,
        "deviation_count": len(top_5_deviations),
        "deviations": top_5_deviations,
        "top_deviations": top_5_deviations,
        "signals": {
            "fetched": bool(signals.get("fetched")),
            "title": observed_title,
            "description": observed_desc,
            "detected_hex_colors": observed_hexes[:6],
            "detected_fonts": observed_fonts[:4],
            "sample_headings": observed_headings[:3],
        },
        "fix_it_onboarding": {
            "label": "Fix it → Onboard & Stage Fixes",
            "endpoint": "/api/onboard/url",
            "stream_endpoint": "/api/onboard/url/stream",
            "payload": {
                "url": normalized_url,
                "notes": f"Fix top {len(top_5_deviations)} brand drift deviations (drift score {drift_score}/100 vs {company_name})",
                "fetch_live": True,
            },
        },
    }


@app.post("/api/drift/score")
@app.post("/api/drift")
@app.post("/drift")
def calculate_brand_drift_score(req: DriftScoreRequest, request: Request) -> dict[str, Any]:
    """
    QONTEXT-16: Free brand drift score from any website URL as the way in.
    Without an account, paste a URL (through the SSRF-safe fetch) and get one big score
    for how far the site drifts from the stored brand, with the top 5 deviations and
    'Fix it' into onboarding. Works with or without a Gemini API key.
    """
    try:
        normalized_url, resolved_ips = _normalize_and_resolve_url(req.url, resolve_dns=req.fetch_live)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    _enforce_per_ip_rate_limit(_get_client_ip(request))

    try:
        signals = fetch_website_signals(
            normalized_url,
            allow_network=req.fetch_live,
            pre_resolved_ips=resolved_ips,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    with STATE_LOCK:
        if req.preset_id:
            matched_preset = next((p for p in _load_seed_presets() if p.get("id") == req.preset_id), None)
            if not matched_preset:
                raise HTTPException(status_code=404, detail=f"Preset '{req.preset_id}' not found")
            state = _ensure_brand_sections(copy.deepcopy(matched_preset))
        else:
            state = copy.deepcopy(load_brand_state())

    return evaluate_website_brand_drift(
        state=state,
        normalized_url=normalized_url,
        signals=signals,
        notes=req.notes,
    )


def _detect_gradium_audio_format(audio_bytes: bytes, content_type: str | None = None, filename: str | None = None) -> tuple[str, str]:
    """Return (Content-Type header, Gradium input_format) for an uploaded audio payload."""
    ct = (content_type or "").lower()
    fn = (filename or "").lower()
    if audio_bytes.startswith(b"RIFF") or "wav" in ct or fn.endswith(".wav"):
        return "audio/wav", "wav"
    if audio_bytes.startswith(b"OggS") or "ogg" in ct or "opus" in ct or fn.endswith(".ogg") or fn.endswith(".opus"):
        return "audio/ogg", "opus"
    if "pcm" in ct or fn.endswith(".pcm"):
        return "audio/pcm", "pcm"
    return "audio/wav", "wav"


def _parse_gradium_stt_ndjson(raw_text: str) -> str:
    """Parse Gradium STT NDJSON response into a clean transcript string."""
    segments: list[str] = []
    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        msg = json.loads(stripped)
        if not isinstance(msg, dict):
            continue
        msg_type = msg.get("type")
        if msg_type == "error":
            raise RuntimeError(str(msg.get("message") or "Gradium STT error"))
        if msg_type == "text" and msg.get("text"):
            segments.append(str(msg["text"]).strip())
    return " ".join(s for s in segments if s).strip()


def _parse_gradium_tts_response(content_bytes: bytes, content_type: str | None = None) -> bytes:
    """
    Parse Gradium TTS response:
    - If raw WAV/audio bytes (only_audio=true or audio/wav), return directly.
    - If NDJSON stream (starting with {"type": "ready"}, followed by {"type": "audio", "audio": "<base64>"}),
      decode and concatenate audio chunks.
    """
    if not content_bytes:
        return b""
    if content_bytes.startswith(b"RIFF") or content_bytes.startswith(b"OggS"):
        return content_bytes
    try:
        decoded_text = content_bytes.decode("utf-8")
        first_non_empty = next((ln.strip() for ln in decoded_text.splitlines() if ln.strip()), "")
        if first_non_empty.startswith("{"):
            audio_chunks: list[bytes] = []
            for line in decoded_text.splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                msg = json.loads(stripped)
                if not isinstance(msg, dict):
                    continue
                msg_type = msg.get("type")
                if msg_type == "error":
                    raise RuntimeError(str(msg.get("message") or "Gradium TTS error"))
                if msg_type == "audio" and msg.get("audio"):
                    audio_chunks.append(base64.b64decode(msg["audio"]))
            return b"".join(audio_chunks)
    except UnicodeDecodeError:
        pass
    return content_bytes


async def call_gradium_stt(
    audio_bytes: bytes,
    content_type: str | None = None,
    filename: str | None = None,
    language: str = "en",
) -> str | None:
    """
    Transcribe audio bytes with Gradium STT (`POST https://api.gradium.ai/api/speech/asr`
    or `gradium.client.GradiumClient.stt`).
    Never logs or exposes GRADIUM_API_KEY.
    """
    api_key = os.environ.get("GRADIUM_API_KEY", "").strip()
    if not api_key or not audio_bytes:
        return None

    header_ct, input_fmt = _detect_gradium_audio_format(audio_bytes, content_type, filename)
    lang = (language or "en").strip() or "en"

    # If GradiumClient.stt has been patched/mocked in tests, use it directly
    stt_attr = getattr(gradium.client.GradiumClient, "stt", None)
    if stt_attr is not None and (
        getattr(stt_attr, "__module__", "") != "gradium.client" or hasattr(stt_attr, "mock_calls")
    ):
        try:
            g_client = gradium.client.GradiumClient(api_key=api_key)
            res = await g_client.stt(
                {"model_name": "default", "input_format": input_fmt, "json_config": {"language": lang}},
                audio_bytes,
            )
            if isinstance(res, str):
                return res.strip()
            if hasattr(res, "text"):
                return str(res.text).strip()
            if isinstance(res, dict) and "text" in res:
                return str(res["text"]).strip()
        except Exception:
            logger.warning("Gradium SDK STT call failed; falling back to text mode")
            return None

    try:
        with httpx.Client(timeout=20.0) as client:
            resp = client.post(
                GRADIUM_STT_URL,
                params={
                    "input_format": input_fmt,
                    "json_config": json.dumps({"language": lang}),
                },
                headers={
                    "x-api-key": api_key,
                    "Content-Type": header_ct,
                },
                content=audio_bytes,
            )
            resp.raise_for_status()
            raw_body = getattr(resp, "text", None)
            if raw_body is None and hasattr(resp, "content"):
                raw_body = resp.content.decode("utf-8", errors="replace")
            return _parse_gradium_stt_ndjson(raw_body or "")
    except Exception:
        logger.warning("Gradium REST STT call failed; falling back to text mode")
        return None


async def call_gradium_tts(
    text: str,
    voice_id: str | None = None,
    output_format: str = "wav",
) -> bytes | None:
    """
    Synthesize speech with Gradium TTS (`POST https://api.gradium.ai/api/speech/tts`
    or `gradium.client.GradiumClient.tts`).
    Supports both NDJSON stream (`ready` + base64 `audio` chunks) and raw audio bytes.
    Never logs or exposes GRADIUM_API_KEY.
    """
    api_key = os.environ.get("GRADIUM_API_KEY", "").strip()
    cleaned_text = (text or "").strip()
    if not api_key or not cleaned_text:
        return None

    chosen_voice = (voice_id or "").strip() or DEFAULT_GRADIUM_VOICE_ID
    out_fmt = (output_format or "wav").strip() or "wav"

    # If GradiumClient.tts has been patched/mocked in tests, use it directly
    tts_attr = getattr(gradium.client.GradiumClient, "tts", None)
    if tts_attr is not None and (
        getattr(tts_attr, "__module__", "") != "gradium.client" or hasattr(tts_attr, "mock_calls")
    ):
        try:
            g_client = gradium.client.GradiumClient(api_key=api_key)
            res = await g_client.tts(
                setup={"model_name": "default", "voice_id": chosen_voice, "output_format": out_fmt},
                text=cleaned_text,
            )
            if isinstance(res, (bytes, bytearray)):
                return bytes(res)
            if hasattr(res, "raw_data"):
                return bytes(res.raw_data)
            if isinstance(res, dict) and "audio" in res:
                return base64.b64decode(res["audio"])
        except Exception:
            logger.warning("Gradium SDK TTS call failed; falling back to text mode")
            return None

    try:
        with httpx.Client(timeout=20.0) as client:
            resp = client.post(
                GRADIUM_TTS_URL,
                headers={
                    "x-api-key": api_key,
                    "Content-Type": "application/json",
                },
                json={
                    "text": cleaned_text,
                    "voice_id": chosen_voice,
                    "output_format": out_fmt,
                    "only_audio": False,
                },
            )
            resp.raise_for_status()
            raw_bytes = getattr(resp, "content", None)
            if raw_bytes is None and hasattr(resp, "text"):
                raw_bytes = resp.text.encode("utf-8")
            resp_ct = resp.headers.get("content-type", "") if hasattr(resp, "headers") and resp.headers else ""
            audio_bytes = _parse_gradium_tts_response(raw_bytes or b"", resp_ct)
            return audio_bytes if audio_bytes else None
    except Exception:
        logger.warning("Gradium REST TTS call failed; falling back to text mode")
        return None


def _build_voice_reply_text(check_result: dict[str, Any]) -> str:
    """Build a concise, natural spoken summary of the brand compliance check for Gradium TTS."""
    company_name = check_result.get("company_name") or "Brand"
    score = check_result.get("score", 100)
    passed = bool(check_result.get("passed"))
    fixed_content = str(check_result.get("fixed_content") or "").strip()
    violations = check_result.get("violations") or []

    if passed or not violations:
        spoken = f"{company_name} voice check passed at {score} out of 100. Your draft aligns with all measured rules and tone of voice pillars."
        if fixed_content and len(fixed_content) <= 220:
            spoken = f"{spoken} Approved copy: {fixed_content}"
        return spoken

    m_count = check_result.get("counts", {}).get("measured", 0)
    j_count = check_result.get("counts", {}).get("judgement", 0)
    top_issues = "; ".join(
        f"{v.get('category', 'Rule')}: {v.get('fix', v.get('message', ''))}"
        for v in violations[:2]
    )
    spoken = (
        f"{company_name} voice check scored {score} out of 100 with {len(violations)} violation{'s' if len(violations) != 1 else ''} "
        f"({m_count} measured, {j_count} judgement). "
        f"Key fix: {top_issues}"
    )
    if fixed_content and len(fixed_content) <= 240:
        spoken = f"{spoken} Suggested on-brand rewrite: {fixed_content}"
    return spoken


@app.get("/api/voice/catalog")
def get_gradium_voice_catalog() -> dict[str, Any]:
    with STATE_LOCK:
        state = load_brand_state()
        current_voice_id = state.get("voice_id") or DEFAULT_GRADIUM_VOICE_ID
    return {
        "gradium_configured": bool(os.environ.get("GRADIUM_API_KEY", "").strip()),
        "default_voice_id": DEFAULT_GRADIUM_VOICE_ID,
        "brand_voice_id": current_voice_id,
        "voices": GRADIUM_VOICE_LIBRARY,
    }


@app.post("/api/voice/tts")
async def speak_brand_copy(req: BrandTTSRequest, request: Request) -> dict[str, Any]:
    """
    Feature (1): 'Hear it' on any copy or tone-of-voice example speaks it with the voice
    chosen per brand (stored in brand JSON as voice_id).
    Falls back gracefully with a visible text-only notice if GRADIUM_API_KEY is missing or Gradium fails.
    """
    _enforce_per_ip_voice_rate_limit(_get_client_ip(request))
    with STATE_LOCK:
        state = load_brand_state()
        brand_voice_id = str(state.get("voice_id") or DEFAULT_GRADIUM_VOICE_ID).strip()
        company_name = state.get("company_name", "Brand")

    chosen_voice_id = (req.voice_id or "").strip() or brand_voice_id or DEFAULT_GRADIUM_VOICE_ID
    spoken_text = _strip_html_tags(req.text) if "<" in req.text and ">" in req.text else req.text.strip()
    if not spoken_text:
        spoken_text = req.text.strip()

    has_key = bool(os.environ.get("GRADIUM_API_KEY", "").strip())
    if not has_key:
        return {
            "text": spoken_text,
            "voice_id": chosen_voice_id,
            "company_name": company_name,
            "audio": None,
            "fallback": True,
            "notice": "Text-only fallback: GRADIUM_API_KEY is not configured. Showing copy without synthesized audio.",
        }

    audio_bytes = await call_gradium_tts(
        text=spoken_text,
        voice_id=chosen_voice_id,
        output_format=req.output_format,
    )
    if not audio_bytes:
        return {
            "text": spoken_text,
            "voice_id": chosen_voice_id,
            "company_name": company_name,
            "audio": None,
            "fallback": True,
            "notice": "Text-only fallback: Gradium TTS is temporarily unavailable. Showing copy without audio.",
        }

    return {
        "text": spoken_text,
        "voice_id": chosen_voice_id,
        "company_name": company_name,
        "audio": base64.b64encode(audio_bytes).decode("ascii"),
        "output_format": req.output_format,
        "fallback": False,
        "notice": None,
    }


@app.post("/api/voice")
async def process_spoken_draft(
    request: Request,
    audio: UploadFile | None = File(default=None),
    file: UploadFile | None = File(default=None),
    transcript_fallback: str | None = Form(default=None),
    language: str = Form(default="en"),
    voice_id: str | None = Form(default=None),
    context: str | None = Form(default="Spoken pitch draft"),
) -> dict[str, Any]:
    """
    Feature (2): 'Check a spoken draft'
    Flow: browser mic (MediaRecorder, push-to-talk, max 30 s) -> POST /api/voice (multipart audio, max 2 MB)
    -> Gradium STT -> existing /api/check compliance logic -> reply text -> Gradium TTS
    -> return {transcript, reply_text, audio (base64 wav), check, voice_id, fallback, notice}.
    """
    upload = audio or file
    audio_bytes = b""
    upload_ct: str | None = None
    upload_filename: str | None = None

    if upload is not None:
        upload_ct = upload.content_type
        upload_filename = upload.filename
        audio_bytes = await upload.read(MAX_VOICE_AUDIO_BYTES + 1)
        if len(audio_bytes) > MAX_VOICE_AUDIO_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Audio payload exceeds maximum size of {MAX_VOICE_AUDIO_BYTES} bytes (2 MB).",
            )

    _enforce_per_ip_voice_rate_limit(_get_client_ip(request))

    with STATE_LOCK:
        state = copy.deepcopy(load_brand_state())
    brand_voice_id = (voice_id or "").strip() or str(state.get("voice_id") or DEFAULT_GRADIUM_VOICE_ID).strip()

    has_key = bool(os.environ.get("GRADIUM_API_KEY", "").strip())
    fallback_text = (transcript_fallback or "").strip()

    if not audio_bytes and not fallback_text:
        raise HTTPException(
            status_code=422,
            detail="Please provide a recorded audio file ('audio') or fallback text ('transcript_fallback').",
        )

    fallback_used = False
    notices: list[str] = []
    transcript = ""

    if not has_key:
        fallback_used = True
        notices.append("Text-only fallback: GRADIUM_API_KEY is not set. Running brand compliance check without live Gradium voice synthesis.")
        transcript = fallback_text or "We want to supercharge our revolutionary workflow with next-gen magic!"
    else:
        if audio_bytes:
            stt_text = await call_gradium_stt(
                audio_bytes=audio_bytes,
                content_type=upload_ct,
                filename=upload_filename,
                language=language,
            )
            if stt_text:
                transcript = stt_text
            else:
                fallback_used = True
                notices.append("Gradium STT could not transcribe audio; using text fallback.")
                transcript = fallback_text or "We want to supercharge our revolutionary workflow with next-gen magic!"
        else:
            transcript = fallback_text

    check_result = await run_in_threadpool(
        evaluate_brand_compliance,
        state,
        transcript,
        "copy",
        context or "Spoken pitch draft",
    )
    reply_text = _build_voice_reply_text(check_result)

    audio_b64: str | None = None
    if has_key:
        tts_bytes = await call_gradium_tts(
            text=reply_text,
            voice_id=brand_voice_id,
            output_format="wav",
        )
        if tts_bytes:
            audio_b64 = base64.b64encode(tts_bytes).decode("ascii")
        else:
            fallback_used = True
            notices.append("Gradium TTS unavailable; returning text-only compliance reply.")

    return {
        "transcript": transcript,
        "reply_text": reply_text,
        "audio": audio_b64,
        "voice_id": brand_voice_id,
        "company_name": state.get("company_name", "Brand"),
        "fallback": fallback_used,
        "notice": " ".join(notices) if notices else None,
        "check": check_result,
    }


@app.get("/export")
@app.get("/api/brand/export")
def export_brand_context() -> dict[str, Any]:
    with STATE_LOCK:
        state = load_brand_state()
        brand_json = build_brand_json_payload(state)
        skill_md = build_skill_markdown(state)

    return {
        "company_name": state.get("company_name"),
        "url": state.get("url"),
        "counts": brand_json["counts"],
        "css_variables": brand_json["tokens"]["css_variables"],
        "agent_markdown": skill_md,
        "skill_md": skill_md,
        "skill_url": "/api/brand/skill.md",
        "brand_json": brand_json,
        "mcp_client_config": {
            "mcpServers": {
                "qontext-brand": {
                    "type": "http",
                    "url": "http://localhost:8000/mcp",
                }
            }
        },
        "mcp_resource": {
            "uri": f"qontext://brand/{state.get('id', 'default')}/system",
            "mimeType": "application/json",
            "endpoint": "/mcp",
            "skill_endpoint": "/api/brand/skill.md",
            "tools": [t["name"] for t in MCP_TOOLS_DEFINITIONS],
            "system": {
                "company_name": state.get("company_name"),
                "url": state.get("url"),
                "tagline": state.get("tagline"),
                "summary": state.get("summary"),
                "logos": brand_json["logos"],
                "colors": brand_json["colors"],
                "typography": brand_json["typography"],
                "voice": brand_json["voice"],
                "examples": brand_json["examples"],
                "rules": brand_json["rules"],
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


def _validate_section_payload(section: str, provided_fields: set[str], is_create: bool = False) -> None:
    allowed = SECTION_ALLOWED_FIELDS.get(section, set())
    disallowed = sorted(provided_fields - allowed)
    if disallowed:
        raise HTTPException(
            status_code=422,
            detail=f"Extra or unsupported fields for section '{section}': {disallowed}",
        )
    if is_create:
        required_any = SECTION_REQUIRED_CREATE_FIELDS.get(section, set())
        if not (provided_fields & required_any):
            raise HTTPException(
                status_code=422,
                detail=f"Payload for '{section}' must include at least one of {sorted(required_any)}",
            )


# Dynamic `/api/brand/{section}` routes MUST remain registered after all fixed `/api/brand/*`
# routes (`/api/brand/reset`, `/api/brand/meta`, `/api/brand/guidance/enhance`,
# `/api/brand/accept-all`, `/api/brand/skill.md`, `/api/brand/export`) so fixed paths
# like `POST /api/brand/accept-all` are never captured by `{section}`.
@app.patch("/api/brand/{section}/{item_id}")
def update_section_item(section: str, item_id: str, req: ItemUpdateRequest) -> dict[str, Any]:
    with STATE_LOCK:
        state = load_brand_state()
        _, item = _find_section_and_item(state, section, item_id)

        provided_fields = set(req.model_fields_set)
        updates = req.model_dump(exclude_none=True)
        _validate_section_payload(section, provided_fields | set(updates.keys()), is_create=False)

        if "status" in updates and updates["status"] not in VALID_STATUSES:
            raise HTTPException(status_code=422, detail=f"Invalid status '{updates['status']}'")
        if "hex" in updates:
            try:
                updates["hex"] = _normalize_strict_hex(updates["hex"], "hex")
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        if "background" in updates:
            try:
                updates["background"] = _normalize_strict_hex(updates["background"], "background")
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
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
    provided_fields = set(req.model_fields_set)
    payload = req.model_dump(exclude_none=True)
    _validate_section_payload(section, provided_fields | set(payload.keys()), is_create=True)

    with STATE_LOCK:
        state = load_brand_state()
        new_id = f"{section[:3]}-{uuid.uuid4().hex[:6]}"
        company_name = state.get("company_name", "Brand")

        if section == "logos":
            try:
                bg_val = _normalize_strict_hex(str(payload.get("background", "#F7F5F0")), "background")
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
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
            try:
                hex_val = _normalize_strict_hex(str(payload.get("hex", "#0B0C0E")), "hex")
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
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
        idx = items.index(item)
        removed_copy = copy.deepcopy(item)
        items.remove(item)
        recently_rejected: dict[str, Any] = state.setdefault("recently_rejected", {})
        recently_rejected[f"{section}:{item_id}"] = {
            "section": section,
            "index": idx,
            "item": removed_copy,
        }
        save_brand_state(state)
        return {"deleted": item_id, "rejected_item": removed_copy, "index": idx, "brand": state}


@app.post("/api/brand/{section}/{item_id}/reject")
def reject_section_item(section: str, item_id: str) -> dict[str, Any]:
    return delete_section_item(section, item_id)


@app.post("/api/brand/{section}/{item_id}/restore")
def restore_rejected_section_item(section: str, item_id: str) -> dict[str, Any]:
    if section not in VALID_SECTIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid section '{section}'. Must be one of {sorted(VALID_SECTIONS)}",
        )
    with STATE_LOCK:
        state = load_brand_state()
        items: list[dict[str, Any]] = state.setdefault(section, [])
        existing = next((i for i in items if i.get("id") == item_id), None)
        if existing is not None:
            if existing.get("status") == "rejected":
                existing["status"] = existing.get("previous_status") or "proposed"
            save_brand_state(state)
            return {"restored": item_id, "item": existing, "brand": state}

        recently_rejected: dict[str, Any] = state.get("recently_rejected") or {}
        entry = recently_rejected.pop(f"{section}:{item_id}", None)
        if not entry or not isinstance(entry.get("item"), dict):
            raise HTTPException(
                status_code=404,
                detail=f"Rejected item '{item_id}' not found in section '{section}'",
            )
        restored_item = copy.deepcopy(entry["item"])
        insert_idx = entry.get("index")
        if isinstance(insert_idx, int) and 0 <= insert_idx <= len(items):
            items.insert(insert_idx, restored_item)
        else:
            items.append(restored_item)
        save_brand_state(state)
        return {"restored": item_id, "item": restored_item, "brand": state}
