"""An AI agent designs a brand kit from a blank canvas, using only the Qontext MCP server.

1. Reads the brand over MCP (get_brand_context, get_tokens).
2. Asks Gemini to design each item (website hero, mug, pen, business card, letterhead) as an SVG.
3. Scores every design with the MCP check_output tool.
4. Writes a before/after gallery: blank canvas next to the on-brand result, with the score.

Usage:
    export GEMINI_API_KEY=...            # Google AI Studio key
    python examples/agent_brand_kit.py --mcp http://localhost:8000/mcp --out brand-kit
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import html
import json
import os
import re
import urllib.request
from pathlib import Path

ITEMS = {
    "website-hero": "a landing page hero section for the company website (1200x675): headline, one-line subhead, primary button, simple layout",
    "mug": "a product mockup of a ceramic coffee mug with the brand mark and a short on-voice line printed on it (800x600)",
    "pen": "a product mockup of a branded ballpoint pen lying diagonally, with the wordmark printed on the barrel (800x600)",
    "business-card": "the front of a business card (1050x600) for a fictional team member, with name, role, email placeholder and the mark",
    "letterhead": "an A4 letterhead page (595x842) with the mark, a header rule, address line placeholder and footer",
}


def mcp(url: str, tool: str, args: dict) -> dict:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    res = json.load(urllib.request.urlopen(req, timeout=60))["result"]
    text = res["content"][0]["text"] if "content" in res else json.dumps(res)
    return json.loads(text)


def gemini(prompt: str) -> str:
    key = os.environ["GEMINI_API_KEY"]
    model = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = json.dumps({"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.5}}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", "x-goog-api-key": key})
    data = json.load(urllib.request.urlopen(req, timeout=150))
    return data["candidates"][0]["content"]["parts"][0]["text"]


def clean_svg(raw: str) -> str:
    m = re.search(r"<svg[\s\S]*</svg>", raw)
    if not m:
        raise ValueError("no <svg> in model output")
    svg = m.group(0)
    svg = re.sub(r"<script[\s\S]*?</script>", "", svg, flags=re.I)  # never ship scripts
    svg = re.sub(r"\son\w+\s*=\s*(\"[^\"]*\"|'[^']*')", "", svg)  # nor event handlers
    return svg


def design(mcp_url: str, context: dict, tokens: dict, name: str, brief: str) -> dict:
    prompt = (
        "You are a brand designer agent. The ONLY source of truth for the brand is this JSON from the company "
        "Qontext MCP server. Use its exact colour hex values, font families, tone of voice and do/don't rules, and follow "
        "every agent_guidance field.\n\n"
        f"BRAND CONTEXT:\n{json.dumps(context)[:12000]}\n\nTOKENS:\n{json.dumps(tokens)[:6000]}\n\n"
        f"Design {brief}. Start from a blank canvas. Return ONE self-contained SVG (no scripts, no external images, "
        "fonts by family name with the fallbacks given), with a viewBox, and nothing else."
    )
    svg = clean_svg(gemini(prompt))
    check = mcp(mcp_url, "check_output", {"content": svg, "format": "html", "context": f"{name} design"})
    return {"name": name, "svg": svg, "score": check.get("score"), "passed": check.get("passed")}


def gallery(company: str, results: list[dict]) -> str:
    cards = []
    for r in results:
        title = html.escape(r["name"].replace("-", " ").title())
        cards.append(
            f'<section><h2>{title}</h2><div class="pair">'
            '<figure><div class="blank">Blank canvas</div><figcaption>Before</figcaption></figure>'
            f'<figure><div class="art">{r["svg"]}</div><figcaption>After: designed by an AI agent from the MCP brand. '
            f'Brand check score <b>{r["score"]}</b>/100</figcaption></figure></div></section>'
        )
    style = (
        "body{margin:0;background:#f7f5f0;color:#0b0c0e;font:16px/1.5 system-ui,sans-serif}"
        "main{max-width:1200px;margin:0 auto;padding:24px 16px}"
        ".pair{display:grid;grid-template-columns:1fr 2fr;gap:16px;align-items:start}"
        "@media(max-width:700px){.pair{grid-template-columns:1fr}}"
        ".blank{aspect-ratio:4/3;background:#fff;border:1px dashed #5c6068;display:grid;place-items:center;color:#5c6068}"
        ".art svg{width:100%;height:auto;background:#fff;border:1px solid rgba(11,12,14,.12)}"
        "figure{margin:0}figcaption{font-size:14px;color:#5c6068;margin-top:6px}"
        "h1{font-size:32px;margin:0 0 4px}h2{font-size:22px;margin:32px 0 8px}"
    )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(company)} brand kit</title><style>{style}</style></head><body><main>"
        f"<h1>{html.escape(company)}: brand kit from a blank canvas</h1>"
        "<p>Each item was designed by an AI agent (Gemini) that only knew the brand through the Qontext MCP server "
        "(get_brand_context, get_tokens), then scored with the MCP check_output tool. "
        "Source: <code>examples/agent_brand_kit.py</code>.</p>" + "".join(cards) + "</main></body></html>"
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mcp", default="http://localhost:8000/mcp")
    ap.add_argument("--out", default="brand-kit")
    a = ap.parse_args()
    context = mcp(a.mcp, "get_brand_context", {"include_skill_md": False})
    tokens = mcp(a.mcp, "get_tokens", {"category": "all"})
    company = context.get("company_name") or (context.get("company") or {}).get("name") or "Brand"
    results = []
    with cf.ThreadPoolExecutor(max_workers=5) as ex:
        futs = {ex.submit(design, a.mcp, context, tokens, n, b): n for n, b in ITEMS.items()}
        for f in cf.as_completed(futs):
            try:
                results.append(f.result())
                print("done", futs[f], "score", results[-1]["score"])
            except Exception as e:  # keep the others
                print("failed", futs[f], type(e).__name__, str(e)[:120])
    order = list(ITEMS)
    results.sort(key=lambda r: order.index(r["name"]))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for r in results:
        (out / f'{r["name"]}.svg').write_text(r["svg"], encoding="utf-8")
    (out / "index.html").write_text(gallery(company, results), encoding="utf-8")
    print("wrote", out / "index.html")


if __name__ == "__main__":
    main()
