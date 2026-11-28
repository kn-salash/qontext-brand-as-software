(() => {
  let currentBrand = null;
  let exportPayload = null;
  let latestCheckResult = null;
  let latestDemoResult = null;
  let latestDriftResult = null;
  let tasteCheckSession = null;
  let tasteCheckViewingIndex = 0;
  let latestBrandSoFar = null;
  let savedVersions = [];
  let totalIssuesFixedCount = 0;
  let activeExportTab = "markdown";
  let showProposedOnly = false;
  let geminiState = {
    configured: false,
    model: "gemini-3.8-flash",
  };
  let modalState = {
    mode: "edit", // "edit" | "add"
    section: "colors",
    itemId: null,
  };

  const SECTION_SCHEMAS = {
    logos: [
      { name: "name", label: "Logo / Mark Title", type: "text", placeholder: "Primary Geometric Glyph", required: true },
      { name: "variant", label: "Lockup Variant", type: "text", placeholder: "Primary Mark (Dark on Light)", required: true },
      { name: "background", label: "Recommended Surface Hex", type: "text", placeholder: "#FFFFFF", required: true },
      { name: "clearspace", label: "Clearspace & Minimum Size Rule", type: "text", placeholder: "Minimum 16px clearspace; min height 24px", required: true },
      { name: "usage", label: "Placement & Surface Usage", type: "textarea", placeholder: "Primary navigation header and light editorial mastheads." },
      { name: "svg", label: "Inline SVG Markup (optional)", type: "textarea", placeholder: "<svg viewBox=\"0 0 64 64\">...</svg>" },
    ],
    colors: [
      { name: "name", label: "Swatch Name", type: "text", placeholder: "Process Cyan", required: true },
      { name: "hex", label: "Hex Code (#RRGGBB)", type: "text", placeholder: "#00678A", required: true },
      { name: "role", label: "Functional Role", type: "text", placeholder: "Brand Accent / Interactive Trigger", required: true },
      { name: "usage", label: "Design System Usage", type: "textarea", placeholder: "Use sparingly (<8% viewport) for primary CTAs." },
    ],
    typography: [
      { name: "role", label: "Typographic Role", type: "text", placeholder: "Display & Headlines", required: true },
      { name: "family", label: "Font Family", type: "text", placeholder: "Archivo", required: true },
      { name: "fallback", label: "CSS Fallback Stack", type: "text", placeholder: "system-ui, -apple-system, sans-serif", required: true },
      { name: "weight", label: "Approved Weights", type: "text", placeholder: "750 / 850", required: true },
      { name: "scale", label: "Size / Line-Height / Tracking Scale", type: "text", placeholder: "3.25rem / 0.94 line-height / -0.025em tracking", required: true },
      { name: "usage", label: "Application Context", type: "textarea", placeholder: "Hero statements and proof sheet headers." },
    ],
    voice: [
      { name: "pillar", label: "Voice Pillar Title", type: "text", placeholder: "Architectural Clarity", required: true },
      { name: "description", label: "Voice Principle & Cadence", type: "textarea", placeholder: "Speak with the precision of a principal designer and systems engineer.", required: true },
      { name: "example", label: "Canonical Copy Benchmark", type: "textarea", placeholder: "Codify typographic hierarchy so every agent ships on-brand.", required: true },
    ],
    examples: [
      { name: "title", label: "Exemplar Title", type: "text", placeholder: "Hero Section — Landing Page Masthead", required: true },
      { name: "category", label: "Artifact Category", type: "text", placeholder: "Landing Page UI / Editorial Copy", required: true },
      { name: "description", label: "Why This Exemplifies the Brand", type: "textarea", placeholder: "Combines display headline, monospace badge, and high-contrast proof sheet surface.", required: true },
      { name: "snippet", label: "Reference HTML or Copy Snippet", type: "textarea", placeholder: "<section>...</section>", required: true },
    ],
    rules: [
      { name: "category", label: "Guardrail Domain", type: "text", placeholder: "Typography / Colour / Voice / Layout", required: true },
      { name: "do", label: "DO (Mandatory Pattern)", type: "textarea", placeholder: "Pair high-contrast display headlines with monospace specs.", required: true },
      { name: "dont", label: "DON'T (Strictly Prohibited)", type: "textarea", placeholder: "Never set headlines in ALL CAPS or use neon gradients.", required: true },
    ],
  };

  let activeUndoHandler = null;

  function showToast(msg, options = {}) {
    const el = document.getElementById("toastBanner");
    if (!el) return;
    const msgSpan = document.getElementById("toastMessageText");
    const undoBtn = document.getElementById("toastUndoBtn");
    const durationMs = typeof options.durationMs === "number" ? options.durationMs : (options.onUndo ? 5000 : 2800);

    if (msgSpan) {
      msgSpan.textContent = msg;
    } else {
      el.textContent = msg;
    }

    if (undoBtn) {
      if (typeof options.onUndo === "function") {
        activeUndoHandler = options.onUndo;
        undoBtn.textContent = options.undoLabel || "Undo";
        undoBtn.classList.remove("hidden");
      } else {
        activeUndoHandler = null;
        undoBtn.classList.add("hidden");
      }
    }

    el.classList.remove("hidden");
    clearTimeout(window.__toastTimer);
    window.__toastTimer = setTimeout(() => {
      el.classList.add("hidden");
      activeUndoHandler = null;
      if (undoBtn) undoBtn.classList.add("hidden");
    }, durationMs);
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  const DEFAULT_LOGO_SVG =
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="none"><rect x="8" y="8" width="48" height="48" rx="2" fill="#000000"/><circle cx="32" cy="32" r="12" stroke="#00AEEF" stroke-width="4"/></svg>';

  function svgToDataUri(rawSvg) {
    let svg = String(rawSvg || "").trim();
    if (!svg.toLowerCase().startsWith("<svg")) {
      svg = DEFAULT_LOGO_SVG;
    } else if (!/xmlns\s*=/i.test(svg)) {
      svg = svg.replace(/^<svg\b/i, '<svg xmlns="http://www.w3.org/2000/svg"');
    }
    return `data:image/svg+xml;utf8,${encodeURIComponent(svg)}`;
  }

  function statusBadgeHtml(status) {
    const st = status || "accepted";
    const cls =
      st === "accepted"
        ? "status-badge-accepted"
        : st === "rejected"
        ? "status-badge-rejected"
        : "status-badge-proposed";
    return `<span class="status-badge ${cls}">${escapeHtml(st)}</span>`;
  }

  function filterVisibleItems(items) {
    if (!showProposedOnly) return items;
    return (items || []).filter((item) => item.status === "proposed");
  }

  function actionFooterHtml(section, item) {
    const isAccepted = item.status === "accepted";
    const acceptLabel = isAccepted ? "✓ Accepted" : "✓ Accept";
    const acceptCls = isAccepted ? "btn-pass" : "btn-proof";
    return `
      <div class="mt-4 pt-3 flex items-center justify-between gap-2 flex-wrap" style="border-top: var(--border-hair);">
        <div class="flex items-center gap-1.5 flex-wrap">
          <button
            type="button"
            data-status-toggle="${section}:${item.id}:accepted"
            class="${acceptCls} text-xs font-mono-code"
            title="Accept into active agent system"
          >${acceptLabel}</button>
          <button
            type="button"
            data-edit-item="${section}:${item.id}"
            class="btn-proof text-xs font-mono-code"
          >✎ Edit + Guidance</button>
        </div>
        <button
          type="button"
          data-reject-item="${section}:${item.id}"
          data-delete-item="${section}:${item.id}"
          aria-label="Reject item"
          class="btn-magenta text-xs font-mono-code"
          title="Reject item"
        >✕ Reject</button>
      </div>
    `;
  }

  function agentGuidanceBlockHtml(section, item) {
    return `
      <div class="agent-guidance-box">
        <div class="flex items-center justify-between gap-2 mb-1.5 flex-wrap">
          <span class="font-mono-code text-xs uppercase font-bold" style="color: var(--yellow);">⚡ Guidance for Agents</span>
          <button
            type="button"
            data-enhance-guidance="${section}:${item.id}"
            class="btn-yellow text-xs font-mono-code"
            title="Synthesize sharper agent rules"
          >✦ Sharpen</button>
        </div>
        <p class="text-xs font-mono-code">${escapeHtml(item.agent_guidance || "Follow brand token specs.")}</p>
      </div>
    `;
  }

  function renderLogos(logos) {
    const container = document.getElementById("logosGrid");
    if (!container) return;
    container.innerHTML = logos
      .map((item) => {
        const bg = item.background || "var(--sheet)";
        const dataUri = svgToDataUri(item.svg);
        return `
          <article class="proof-sheet flex flex-col justify-between">
            <div>
              <div
                class="logo-preview-frame"
                style="background-color: ${escapeHtml(bg)};"
              >
                <img
                  src='${escapeHtml(dataUri)}'
                  alt="${escapeHtml(item.name || "Brand Logo")}"
                  class="logo-preview-img"
                />
                <span class="absolute bottom-2 right-2 status-badge" style="background: var(--ink); color: var(--sheet);">${escapeHtml(bg)}</span>
              </div>
              <div class="flex items-start justify-between gap-2">
                <div>
                  <span class="proof-meta-kicker">${escapeHtml(item.variant)}</span>
                  <h3 class="type-section text-base mt-0.5">${escapeHtml(item.name)}</h3>
                </div>
                ${statusBadgeHtml(item.status)}
              </div>
              <p class="text-xs mt-2" style="color: var(--graphite);">${escapeHtml(item.usage)}</p>
              <div class="mt-2 p-2 font-mono-code text-xs" style="background: var(--booth); border: var(--border-hair);">
                Clearspace: ${escapeHtml(item.clearspace)}
              </div>
              ${agentGuidanceBlockHtml("logos", item)}
            </div>
            ${actionFooterHtml("logos", item)}
          </article>
        `;
      })
      .join("");
  }

  function renderColors(colors) {
    const container = document.getElementById("colorsGrid");
    if (!container) return;
    container.innerHTML = colors
      .map((item) => {
        return `
          <article class="proof-sheet flex flex-col justify-between">
            <div>
              <div class="swatch-chip-block mb-3" style="background-color: ${escapeHtml(item.hex)};">
                <span class="status-badge" style="background: var(--ink); color: var(--sheet);">${escapeHtml(item.hex)}</span>
                <button
                  type="button"
                  data-copy-text="${escapeHtml(item.hex)}"
                  class="btn-proof font-mono-code text-xs"
                >Copy Hex</button>
              </div>
              <div class="flex items-start justify-between gap-2">
                <div>
                  <span class="proof-meta-kicker">${escapeHtml(item.role)}</span>
                  <h3 class="type-section text-base mt-0.5">${escapeHtml(item.name)}</h3>
                </div>
                ${statusBadgeHtml(item.status)}
              </div>
              <p class="text-xs mt-2" style="color: var(--graphite);">${escapeHtml(item.usage)}</p>
              ${agentGuidanceBlockHtml("colors", item)}
            </div>
            ${actionFooterHtml("colors", item)}
          </article>
        `;
      })
      .join("");
  }

  function renderTypography(typography) {
    const container = document.getElementById("typographyGrid");
    if (!container) return;
    container.innerHTML = typography
      .map((item) => {
        return `
          <article class="proof-sheet flex flex-col justify-between">
            <div>
              <div class="flex items-start justify-between gap-2 mb-3">
                <div>
                  <span class="proof-meta-kicker proof-meta-kicker--cyan">${escapeHtml(item.role)}</span>
                  <h3 class="type-section text-lg mt-0.5">${escapeHtml(item.family)}</h3>
                </div>
                ${statusBadgeHtml(item.status)}
              </div>

              <div class="p-3.5 mb-3" style="background: var(--booth); border: var(--border-control);">
                <p class="text-xl font-bold" style="font-family: '${escapeHtml(item.family)}', ${escapeHtml(item.fallback)};">
                  Taste codified for every agent you run.
                </p>
                <div class="mt-2 flex flex-wrap gap-2 font-mono-code text-xs" style="color: var(--graphite);">
                  <span>Weight: ${escapeHtml(item.weight)}</span>
                  <span>•</span>
                  <span>Scale: ${escapeHtml(item.scale)}</span>
                </div>
              </div>

              <p class="text-xs" style="color: var(--graphite);">${escapeHtml(item.usage)}</p>
              ${agentGuidanceBlockHtml("typography", item)}
            </div>
            ${actionFooterHtml("typography", item)}
          </article>
        `;
      })
      .join("");
  }

  function renderVoice(voice) {
    const container = document.getElementById("voiceGrid");
    if (!container) return;
    container.innerHTML = voice
      .map((item) => {
        return `
          <article class="proof-sheet flex flex-col justify-between">
            <div>
              <div class="flex items-start justify-between gap-2 mb-2 flex-wrap">
                <div>
                  <span class="proof-meta-kicker proof-meta-kicker--magenta">Voice Pillar</span>
                  <h3 class="type-section text-xl mt-0.5">${escapeHtml(item.pillar)}</h3>
                </div>
                <div class="flex items-center gap-1.5 flex-wrap">
                  <button
                    type="button"
                    data-speak-text="${escapeHtml(item.example)}"
                    class="btn-ink text-xs font-mono-code"
                    title="Hear this tone-of-voice example with the brand's Gradium voice"
                  >🔊 Hear it</button>
                  ${statusBadgeHtml(item.status)}
                </div>
              </div>
              <p class="text-xs" style="color: var(--graphite);">${escapeHtml(item.description)}</p>
              <blockquote class="mt-3 p-3 text-xs italic" style="background: var(--booth); border-left: 0.25rem solid var(--ink);">
                “${escapeHtml(item.example)}”
              </blockquote>
              ${agentGuidanceBlockHtml("voice", item)}
            </div>
            ${actionFooterHtml("voice", item)}
          </article>
        `;
      })
      .join("");
  }

  function renderExamples(examples) {
    const container = document.getElementById("examplesGrid");
    if (!container) return;
    container.innerHTML = examples
      .map((item) => {
        return `
          <article class="proof-sheet flex flex-col justify-between">
            <div>
              <div class="flex items-start justify-between gap-2 mb-2 flex-wrap">
                <div>
                  <span class="status-badge" style="background: var(--booth); color: var(--ink); border: 0.0625rem solid var(--ink);">${escapeHtml(item.category)}</span>
                  <h3 class="type-section text-base mt-1.5">${escapeHtml(item.title)}</h3>
                </div>
                <div class="flex items-center gap-1.5 flex-wrap">
                  <button
                    type="button"
                    data-speak-text="${escapeHtml(item.snippet)}"
                    class="btn-ink text-xs font-mono-code"
                    title="Hear this copy example with the brand's Gradium voice"
                  >🔊 Hear it</button>
                  ${statusBadgeHtml(item.status)}
                </div>
              </div>
              <p class="text-xs mb-3" style="color: var(--graphite);">${escapeHtml(item.description)}</p>
              <pre>${escapeHtml(item.snippet)}</pre>
              ${agentGuidanceBlockHtml("examples", item)}
            </div>
            ${actionFooterHtml("examples", item)}
          </article>
        `;
      })
      .join("");
  }

  function renderRules(rules) {
    const container = document.getElementById("rulesGrid");
    if (!container) return;
    container.innerHTML = rules
      .map((item) => {
        return `
          <article class="proof-sheet flex flex-col justify-between">
            <div>
              <div class="flex items-start justify-between gap-2 mb-3">
                <span class="status-badge" style="background: var(--ink); color: var(--sheet);">${escapeHtml(item.category)}</span>
                ${statusBadgeHtml(item.status)}
              </div>
              <div class="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <div class="proof-mark-pass">
                  <span class="proof-mark-pill-pass">✓ DO</span>
                  <p class="text-xs mt-1.5">${escapeHtml(item.do)}</p>
                </div>
                <div class="proof-mark-violation">
                  <span class="proof-mark-pill-violation">✕ DON'T</span>
                  <p class="text-xs mt-1.5">${escapeHtml(item.dont)}</p>
                </div>
              </div>
              ${agentGuidanceBlockHtml("rules", item)}
            </div>
            ${actionFooterHtml("rules", item)}
          </article>
        `;
      })
      .join("");
  }

  function buildClientBrandSoFarFallback(brand) {
    if (!brand) return null;
    const colors = brand.colors || [];
    const typo = brand.typography || [];
    const voice = brand.voice || [];
    const inkHex = (colors[0] && colors[0].hex) || "#0B0C0E";
    const canvasHex = (colors[1] && colors[1].hex) || "#F7F5F0";
    const accentHex = (colors[2] && colors[2].hex) || "#FF4F1F";
    const displayTypo = typo[0] || { role: "Display & Headlines", family: "Instrument Serif", fallback: "Georgia, serif", weight: "400", scale: "3.25rem / 1.06" };
    const bodyTypo = typo[1] || { role: "UI & Body Copy", family: "Inter", fallback: "system-ui, sans-serif", weight: "400 / 500", scale: "1.0rem / 1.6" };
    return {
      title: "Your brand so far",
      company_name: brand.company_name || "Qontext",
      url: brand.url || "https://qontext.ai",
      tagline: brand.tagline || "Brand as Software",
      surface_polarity: {
        ink_hex: inkHex,
        canvas_hex: canvasHex,
        accent_hex: accentHex,
      },
      swatches: colors.slice(0, 6).map((c) => ({
        id: c.id,
        name: c.name,
        hex: c.hex,
        role: c.role,
        status: c.status || "accepted",
        guess: Boolean(c.is_guess),
      })),
      type_samples: [
        {
          role: displayTypo.role,
          family: displayTypo.family,
          fallback: displayTypo.fallback,
          weight: displayTypo.weight,
          scale: displayTypo.scale,
          sample_text: `${brand.company_name || "Qontext"} — ${(brand.tagline || "").slice(0, 64)}`,
        },
        {
          role: bodyTypo.role,
          family: bodyTypo.family,
          fallback: bodyTypo.fallback,
          weight: bodyTypo.weight,
          scale: bodyTypo.scale,
          sample_text: (voice[0] && voice[0].example) || "Taste codified for every agent you run.",
        },
      ],
      voice_pillar: (voice[0] && voice[0].pillar) || "Architectural Clarity",
      voice_sample: (voice[0] && voice[0].example) || "Taste codified for every agent you run.",
      version_count: (brand.versions || []).length,
      latest_version_number: (brand.versions || []).length,
    };
  }

  function renderOptionSwatchAndType(prefix, opt) {
    if (!opt) return;
    const sw = opt.swatch || {};
    const ts = opt.type_sample || {};
    const primaryHex = sw.primary_hex || "#F7F5F0";
    const secondaryHex = sw.secondary_hex || "#0B0C0E";
    const accentHex = sw.accent_hex || "#FF4F1F";

    const roleEl = document.getElementById(`${prefix}Role`);
    if (roleEl) roleEl.textContent = sw.role || "Brand Token";

    const labelEl = document.getElementById(`${prefix}Label`);
    if (labelEl) labelEl.textContent = opt.label || "";

    const descEl = document.getElementById(`${prefix}Desc`);
    if (descEl) descEl.textContent = opt.description || "";

    const swatchBox = document.getElementById(`${prefix}SwatchBox`);
    if (swatchBox) {
      swatchBox.style.backgroundColor = primaryHex;
      swatchBox.style.color = secondaryHex;
      swatchBox.innerHTML = `
        <div class="flex items-center gap-1.5 flex-wrap">
          <span class="status-badge" style="background: var(--ink); color: var(--sheet);">${escapeHtml(primaryHex)}</span>
          <span class="status-badge" style="background: ${escapeHtml(accentHex)}; color: var(--sheet); border: 0.0625rem solid var(--ink);">${escapeHtml(accentHex)}</span>
        </div>
        <span class="status-badge" style="background: var(--sheet); color: var(--ink); border: 0.0625rem solid var(--ink);">${escapeHtml(sw.name || "Swatch")}</span>
      `;
    }

    const typeBox = document.getElementById(`${prefix}TypeBox`);
    if (typeBox) {
      const fam = ts.family || "Archivo";
      const fb = ts.fallback || "system-ui, sans-serif";
      const wt = ts.weight || "600";
      const sc = ts.scale || "1.25rem / 1.2";
      const sampleTxt = ts.text || "Taste codified for every agent you run.";
      typeBox.innerHTML = `
        <div class="flex items-center justify-between gap-2 mb-1 flex-wrap">
          <span class="font-mono-code text-xs font-bold">${escapeHtml(fam)}</span>
          <span class="font-mono-code text-xs" style="color: var(--graphite);">Wt ${escapeHtml(wt)} • ${escapeHtml(sc)}</span>
        </div>
        <p class="text-base font-bold" style="font-family: '${escapeHtml(fam)}', ${escapeHtml(fb)};">
          ${escapeHtml(sampleTxt)}
        </p>
      `;
    }
  }

  function renderBrandSoFarPreview(preview, versionsList = []) {
    if (!preview) return;
    latestBrandSoFar = preview;
    const polarity = preview.surface_polarity || {};
    const inkHex = polarity.ink_hex || "#0B0C0E";
    const canvasHex = polarity.canvas_hex || "#F7F5F0";
    const accentHex = polarity.accent_hex || "#FF4F1F";

    const versionPill = document.getElementById("brandSoFarVersionPill");
    if (versionPill) {
      const vNum = preview.latest_version_number || versionsList.length || 0;
      versionPill.textContent = vNum > 0 ? `v${vNum} Saved` : "v0 (Initial Scan)";
    }

    const card = document.getElementById("brandSoFarPreviewCard");
    if (card) {
      const primaryType = (preview.type_samples && preview.type_samples[0]) || {
        family: "Instrument Serif",
        fallback: "Georgia, serif",
      };
      card.style.backgroundColor = canvasHex;
      card.style.color = inkHex;
      card.innerHTML = `
        <div class="flex items-center justify-between gap-2 flex-wrap">
          <span class="font-mono-code text-xs uppercase px-2 py-0.5 font-bold" style="background: ${escapeHtml(inkHex)}; color: ${escapeHtml(canvasHex)};">
            ${escapeHtml(preview.company_name || "Brand")}
          </span>
          <span class="font-mono-code text-xs px-2 py-0.5 font-bold" style="background: ${escapeHtml(accentHex)}; color: var(--sheet); border: 0.0625rem solid var(--ink);">
            ${escapeHtml(accentHex)}
          </span>
        </div>
        <h4 class="text-lg font-bold" style="font-family: '${escapeHtml(primaryType.family)}', ${escapeHtml(primaryType.fallback || "sans-serif")};">
          ${escapeHtml(preview.tagline || "Taste codified for every agent you run.")}
        </h4>
        <p class="text-xs font-mono-code">
          Voice: <strong>${escapeHtml(preview.voice_pillar || "Architectural Clarity")}</strong> — “${escapeHtml((preview.voice_sample || "").slice(0, 96))}”
        </p>
      `;
    }

    const swatchesStrip = document.getElementById("brandSoFarSwatchesStrip");
    if (swatchesStrip) {
      const swatches = preview.swatches || [];
      swatchesStrip.innerHTML = swatches
        .slice(0, 6)
        .map(
          (sw) => `
          <div class="p-1.5 font-mono-code text-xs flex flex-col justify-between" style="background: var(--booth); border: 0.0625rem solid var(--ink);">
            <div class="h-5 w-full mb-1" style="background: ${escapeHtml(sw.hex)}; border: 0.0625rem solid var(--ink);"></div>
            <span class="font-bold truncate" title="${escapeHtml(sw.name)}">${escapeHtml(sw.hex)}</span>
            <span class="truncate" style="color: var(--graphite); font-size: 0.65rem;">${sw.guess ? "? GUESS" : escapeHtml(sw.status || "accepted")}</span>
          </div>
        `
        )
        .join("");
    }

    const typeList = document.getElementById("brandSoFarTypeSamplesList");
    if (typeList) {
      const samples = preview.type_samples || [];
      typeList.innerHTML = samples
        .slice(0, 3)
        .map(
          (ts) => `
          <div class="p-2" style="background: var(--booth); border: 0.0625rem solid var(--ink);">
            <div class="flex items-center justify-between gap-2 font-mono-code text-xs">
              <span class="font-bold">${escapeHtml(ts.role)}</span>
              <span style="color: var(--cyan);">${escapeHtml(ts.family)}</span>
            </div>
            <p class="text-xs mt-0.5 truncate" style="font-family: '${escapeHtml(ts.family)}', ${escapeHtml(ts.fallback || "sans-serif")};">
              ${escapeHtml(ts.sample_text)}
            </p>
          </div>
        `
        )
        .join("");
    }
  }

  function renderTasteVersions(versionsList = []) {
    savedVersions = Array.isArray(versionsList) ? versionsList : [];
    const badge = document.getElementById("tasteCheckVersionBadge");
    if (badge) {
      badge.textContent = `Saved Versions: ${savedVersions.length}`;
    }
    const countLabel = document.getElementById("tasteVersionsCountLabel");
    if (countLabel) {
      countLabel.textContent = `${savedVersions.length} version${savedVersions.length === 1 ? "" : "s"}`;
    }
    const listEl = document.getElementById("tasteVersionsList");
    if (!listEl) return;
    if (savedVersions.length === 0) {
      listEl.innerHTML = `<p class="text-xs font-mono-code" style="color: var(--graphite);">Answer any question on the left to save v1.</p>`;
      return;
    }
    listEl.innerHTML = savedVersions
      .slice()
      .reverse()
      .map(
        (v) => `
        <div class="p-2 flex items-center justify-between gap-2 font-mono-code text-xs" style="background: var(--booth); border: 0.0625rem solid var(--ink);">
          <div class="min-w-0 flex-1">
            <div class="flex items-center gap-1.5">
              <span class="status-badge" style="background: var(--ink); color: var(--yellow);">v${escapeHtml(v.version_number)}</span>
              <span class="font-bold truncate">${escapeHtml(v.topic || "Taste Check")}</span>
            </div>
            <p class="truncate mt-0.5" style="color: var(--graphite);">${escapeHtml(v.choice_label || v.choice)}</p>
          </div>
          <button
            type="button"
            data-restore-version="${escapeHtml(v.id)}"
            class="btn-proof text-xs font-mono-code px-2 py-1"
            title="Restore this saved brand version"
          >↺ Restore</button>
        </div>
      `
      )
      .join("");
  }

  function renderTasteCheckSession(session, preview = null, versionsList = null) {
    if (!session || !Array.isArray(session.questions) || session.questions.length === 0) return;
    tasteCheckSession = session;
    const questions = session.questions;
    if (
      typeof tasteCheckViewingIndex !== "number" ||
      tasteCheckViewingIndex < 0 ||
      tasteCheckViewingIndex >= questions.length
    ) {
      tasteCheckViewingIndex = Number(session.current_index || 0);
    }

    const q = questions[tasteCheckViewingIndex] || questions[0];
    const stepBadge = document.getElementById("tasteCheckStepBadge");
    if (stepBadge) {
      stepBadge.textContent = session.completed
        ? `Completed (${questions.length}/${questions.length})`
        : `Question ${tasteCheckViewingIndex + 1} of ${questions.length}`;
      stepBadge.className = session.completed ? "status-badge status-badge-accepted" : "status-badge status-badge-proposed";
    }

    const dotsContainer = document.getElementById("tasteCheckStepDots");
    if (dotsContainer) {
      dotsContainer.innerHTML = questions
        .map((item, idx) => {
          const isCurrent = idx === tasteCheckViewingIndex;
          const isAnswered = Boolean(item.answer);
          const bg = isCurrent ? "var(--ink)" : isAnswered ? "var(--pass)" : "var(--sheet)";
          const fg = isCurrent || isAnswered ? "var(--sheet)" : "var(--ink)";
          const label = isAnswered ? `✓ Q${idx + 1}` : `Q${idx + 1}`;
          return `
            <button
              type="button"
              data-taste-step-index="${idx}"
              class="btn-proof text-xs font-mono-code px-2.5 py-1"
              style="background: ${bg}; color: ${fg}; min-height: 2rem;"
            >${label}: ${escapeHtml((item.topic || "").replace(/^0\d\s*\/\/\s*/, ""))}</button>
          `;
        })
        .join("");
    }

    const topicEl = document.getElementById("tasteQuestionTopic");
    if (topicEl) topicEl.textContent = q.topic || `Question ${tasteCheckViewingIndex + 1}`;

    const promptEl = document.getElementById("tasteQuestionPrompt");
    if (promptEl) promptEl.textContent = q.prompt || "";

    const answeredPill = document.getElementById("tasteQuestionAnsweredPill");
    if (answeredPill) {
      if (q.answer) {
        answeredPill.textContent = `Saved: ${q.answer_label || q.answer} (${q.version_number ? `v${q.version_number}` : "versioned"})`;
        answeredPill.className = "status-badge status-badge-accepted";
      } else {
        answeredPill.textContent = "One-Click Choice → Saves Version";
        answeredPill.className = "status-badge status-badge-proposed";
      }
    }

    renderOptionSwatchAndType("tasteOptionA", q.option_a);
    renderOptionSwatchAndType("tasteOptionB", q.option_b);

    const subDesc = document.getElementById("tasteSubOptionDesc");
    if (subDesc) {
      const bothDesc = (q.both_option && q.both_option.description) || "Keep both tokens purposefully.";
      const guessDesc = (q.guess_option && q.guess_option.description) || "Leave as a tentative guess.";
      subDesc.textContent = `Both on purpose: ${bothDesc} • Not sure: ${guessDesc}`;
    }

    if (preview) {
      renderBrandSoFarPreview(preview, versionsList || savedVersions);
    }
    if (versionsList) {
      renderTasteVersions(versionsList);
    }
  }

  async function submitTasteCheckChoice(choiceKey) {
    if (!tasteCheckSession || !Array.isArray(tasteCheckSession.questions)) return;
    const questions = tasteCheckSession.questions;
    const currentQ = questions[tasteCheckViewingIndex] || questions[0];
    if (!currentQ) return;

    try {
      const res = await fetch("/api/onboard/taste-check/answer", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          question_id: currentQ.id,
          choice: choiceKey,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        showToast(typeof data.detail === "string" ? data.detail : "Could not save taste check answer");
        return;
      }
      tasteCheckSession = data.taste_check;
      tasteCheckViewingIndex = Number(data.taste_check?.current_index ?? 0);
      renderBrand(data.brand, {
        ...data,
        taste_check: data.taste_check,
        brand_so_far: data.brand_so_far,
        versions: data.versions,
      });
      const vNum = data.version ? data.version.version_number : data.version_count;
      showToast(
        data.taste_check?.completed
          ? `Taste Check complete! Saved version v${vNum} (${data.version?.choice_label || choiceKey})`
          : `Saved version v${vNum} → Advanced to Question ${tasteCheckViewingIndex + 1} of ${data.taste_check?.total_questions || 6}`
      );
    } catch (err) {
      showToast("Network error saving taste check answer");
    }
  }

  function renderLiveSpecimen(brand) {
    const container = document.getElementById("liveSpecimenPreview");
    if (!container || !brand) return;

    const colors = brand.colors || [];
    const darkHex = (colors[0] && colors[0].hex) || "var(--ink)";
    const lightHex = (colors[1] && colors[1].hex) || "var(--sheet)";
    const accentHex = (colors[2] && colors[2].hex) || "var(--cyan)";
    const headFont = (brand.typography && brand.typography[0] && brand.typography[0].family) || "Archivo";
    const voiceSample = (brand.voice && brand.voice[0] && brand.voice[0].example) || brand.tagline;
    const logoSvg = (brand.logos && brand.logos[0] && brand.logos[0].svg) || "";
    const logoDataUri = svgToDataUri(logoSvg);

    container.style.backgroundColor = lightHex;
    container.style.color = darkHex;

    container.innerHTML = `
      <div class="space-y-3">
        <div class="flex items-center justify-between gap-2">
          <div class="w-8 h-8 flex items-center justify-center overflow-hidden" style="border: 0.0625rem solid var(--ink);">
            <img src='${escapeHtml(logoDataUri)}' alt="${escapeHtml(brand.company_name || "Brand")}" class="w-full h-full object-contain" />
          </div>
          <span class="font-mono-code text-xs uppercase px-2 py-0.5 font-bold" style="background:${escapeHtml(darkHex)};color:${escapeHtml(lightHex)}">
            ${escapeHtml(brand.company_name)}
          </span>
        </div>
        <h4 class="text-lg font-bold" style="font-family:'${escapeHtml(headFont)}', sans-serif;">
          ${escapeHtml(brand.tagline)}
        </h4>
        <p class="text-xs">${escapeHtml(voiceSample)}</p>
        <div class="pt-2 flex items-center justify-between gap-2 flex-wrap">
          <span class="inline-block px-3 py-1.5 text-xs font-bold" style="background:${escapeHtml(accentHex)}; color: var(--sheet); border: 0.0625rem solid var(--ink);">
            Primary Agent Trigger
          </span>
          <div class="flex items-center gap-1">
            ${colors
              .slice(0, 4)
              .map(
                (c) =>
                  `<span class="w-4 h-4 inline-block" style="background:${escapeHtml(c.hex)}; border: 0.0625rem solid var(--ink);" title="${escapeHtml(c.name)}"></span>`
              )
              .join("")}
          </div>
        </div>
      </div>
    `;
  }

  function syncPresetSelectWithBrand(brand) {
    const presetSelect = document.getElementById("presetSelect");
    if (!presetSelect || !brand) return;

    const brandId = String(brand.id || "").trim();
    const companyLower = String(brand.company_name || "").trim().toLowerCase();
    const urlLower = String(brand.url || "").trim().toLowerCase();

    const presetMatchers = [
      { id: "qontext-ai", company: "qontext", domain: "qontext.ai" },
      { id: "linear-app", company: "linear", domain: "linear.app" },
      { id: "stripe-com", company: "stripe", domain: "stripe.com" },
    ];

    let matchedId = null;
    for (const pm of presetMatchers) {
      if (
        brandId === pm.id ||
        (brandId === "default" && pm.id === "qontext-ai") ||
        companyLower === pm.company ||
        urlLower.includes(pm.domain)
      ) {
        matchedId = pm.id;
        break;
      }
    }

    const customOpt = presetSelect.querySelector('option[data-custom-brand="true"]');
    if (matchedId) {
      if (customOpt) customOpt.remove();
      presetSelect.value = matchedId;
    } else if (brandId) {
      const optVal = `custom:${brandId}`;
      const label = `${brand.company_name || brandId} (Onboarded)`;
      if (customOpt) {
        customOpt.value = optVal;
        customOpt.textContent = label;
      } else {
        const opt = document.createElement("option");
        opt.value = optVal;
        opt.textContent = label;
        opt.setAttribute("data-custom-brand", "true");
        presetSelect.appendChild(opt);
      }
      presetSelect.value = optVal;
    }
  }

  function clearAgentStepsLog() {
    const stepsList = document.getElementById("agentStepsList");
    if (stepsList) {
      stepsList.innerHTML = "";
    }
  }

  function appendAgentStepLine(stepText) {
    const stepsList = document.getElementById("agentStepsList");
    if (!stepsList || !stepText) return;
    const li = document.createElement("li");
    li.className = "flex items-start gap-1.5 trace-step-fade-in";
    li.innerHTML = `<span style="color: var(--cyan); font-weight: 700;">›</span><span>${escapeHtml(stepText)}</span>`;
    stepsList.appendChild(li);
  }

  function animateSectionsFadeIn() {
    const sectionIds = [
      "proposalReviewBanner",
      "section-logos",
      "section-colors",
      "section-typography",
      "section-voice",
      "section-examples",
      "section-rules",
      "liveSpecimenPreview",
    ];
    sectionIds.forEach((id, idx) => {
      const el = document.getElementById(id);
      if (!el || el.classList.contains("hidden")) return;
      el.classList.remove("section-fade-in");
      void el.offsetWidth;
      el.style.animationDelay = `${idx * 40}ms`;
      el.classList.add("section-fade-in");
    });
  }

  function updateSourceAndEngineLabels(brand, meta = {}) {
    if (typeof meta.gemini_configured === "boolean") {
      geminiState.configured = meta.gemini_configured;
    }
    if (meta.gemini_model) {
      geminiState.model = meta.gemini_model;
    }

    const rawSource = String(
      meta.source_badge || meta.source || (brand && (brand.source_badge || brand.onboarding_source)) || "seed"
    )
      .trim()
      .toLowerCase();

    const applyBadgeStyle = (el) => {
      if (!el) return;
      el.textContent = `SOURCE: ${rawSource.toUpperCase()}`;
      el.setAttribute("data-source-badge", rawSource);
      if (rawSource === "gemini") {
        el.style.backgroundColor = "var(--pass)";
        el.style.color = "var(--sheet)";
      } else if (rawSource === "heuristic") {
        el.style.backgroundColor = "var(--yellow)";
        el.style.color = "var(--ink)";
      } else {
        el.style.backgroundColor = "var(--ink)";
        el.style.color = "var(--sheet)";
      }
    };

    applyBadgeStyle(document.getElementById("brandSourceBadge"));
    applyBadgeStyle(document.getElementById("onboardSourceBadge"));
    applyBadgeStyle(document.getElementById("proposalSourceBadge"));

    const dot = document.getElementById("geminiDot");
    const txt = document.getElementById("geminiStatusText");
    if (!dot || !txt) return;

    const modelName = geminiState.model || "gemini-3.8-flash";
    if (rawSource === "gemini") {
      dot.style.backgroundColor = "var(--pass)";
      txt.textContent = `SOURCE: GEMINI (${modelName})`;
    } else if (rawSource === "heuristic") {
      dot.style.backgroundColor = "var(--yellow)";
      if (geminiState.configured) {
        txt.textContent = `SOURCE: HEURISTIC (Gemini ${modelName} fallback)`;
      } else {
        txt.textContent = "SOURCE: HEURISTIC (Set GEMINI_API_KEY for Gemini)";
      }
    } else {
      if (geminiState.configured) {
        dot.style.backgroundColor = "var(--pass)";
        txt.textContent = `Gemini (${modelName}) Ready • Source: ${rawSource.toUpperCase()}`;
      } else {
        dot.style.backgroundColor = "var(--yellow)";
        txt.textContent = `Engine: Heuristic • Source: ${rawSource.toUpperCase()}`;
      }
    }
  }

  function renderBrand(brand, meta = {}) {
    currentBrand = brand;
    syncPresetSelectWithBrand(brand);
    document.getElementById("brandCompanyName").textContent = brand.company_name || "Brand";
    const driftBrandEl = document.getElementById("driftStoredBrandName");
    if (driftBrandEl) {
      driftBrandEl.textContent = brand.company_name || "Qontext";
    }
    document.getElementById("brandTagline").textContent = brand.tagline || "";
    document.getElementById("brandSummary").textContent = brand.summary || "";

    const urlLink = document.getElementById("brandUrlLink");
    urlLink.textContent = brand.url || "https://qontext.ai";
    urlLink.href = brand.url || "https://qontext.ai";

    updateSourceAndEngineLabels(brand, meta);

    // Populate meta edit inputs
    document.getElementById("metaCompanyInput").value = brand.company_name || "";
    document.getElementById("metaUrlInput").value = brand.url || "";
    document.getElementById("metaTaglineInput").value = brand.tagline || "";
    document.getElementById("metaSummaryInput").value = brand.summary || "";
    const voiceIdVal = brand.voice_id || "2rvLkgYrTjtRKncj";
    const metaVoiceIdInput = document.getElementById("metaVoiceIdInput");
    if (metaVoiceIdInput) metaVoiceIdInput.value = voiceIdVal;
    const metaVoicePresetSelect = document.getElementById("metaVoicePresetSelect");
    if (metaVoicePresetSelect) {
      const hasOption = Array.from(metaVoicePresetSelect.options).some((opt) => opt.value === voiceIdVal);
      if (hasOption) metaVoicePresetSelect.value = voiceIdVal;
    }
    const brandVoiceBadge = document.getElementById("brandVoiceBadge");
    if (brandVoiceBadge) {
      brandVoiceBadge.textContent = `🎙 Voice: ${voiceIdVal}`;
    }
    const gradiumStatusBadge = document.getElementById("gradiumStatusBadge");
    if (gradiumStatusBadge) {
      gradiumStatusBadge.textContent = `Voice: ${voiceIdVal}`;
    }

    // Counts & Proposal Review Banner
    const sections = ["logos", "colors", "typography", "voice", "examples", "rules"];
    let total = 0;
    let totalProposed = 0;
    const proposedBySec = {};
    sections.forEach((sec) => {
      const items = brand[sec] || [];
      const len = items.length;
      const propLen = items.filter((i) => i.status === "proposed").length;
      total += len;
      totalProposed += propLen;
      proposedBySec[sec] = propLen;
      const badge = document.getElementById(`count-${sec}`);
      if (badge) badge.textContent = propLen > 0 ? `${len} (${propLen} new)` : String(len);
    });
    document.getElementById("totalTokenCountBadge").textContent = `${total} items`;

    const proposalBanner = document.getElementById("proposalReviewBanner");
    const proposalSummary = document.getElementById("proposalReviewSummary");
    if (proposalBanner && proposalSummary) {
      if (totalProposed > 0) {
        proposalBanner.classList.remove("hidden");
        proposalSummary.textContent =
          `${totalProposed} proposed (${proposedBySec.colors || 0} colours, ${proposedBySec.typography || 0} type, ${proposedBySec.voice || 0} voice, ${proposedBySec.rules || 0} do/don't rules, ${proposedBySec.logos || 0} logos, ${proposedBySec.examples || 0} examples)`;
      } else {
        proposalBanner.classList.add("hidden");
        if (showProposedOnly) {
          showProposedOnly = false;
          const filterBtn = document.getElementById("filterProposedToggleBtn");
          if (filterBtn) filterBtn.textContent = "Filter: All Items";
        }
      }
    }

    // Agent steps (preserve progressive DOM nodes if preserveStepsLog is requested)
    if (!meta.preserveStepsLog) {
      const stepsList = document.getElementById("agentStepsList");
      if (stepsList) {
        const steps = brand.agent_steps || [];
        stepsList.innerHTML = steps
          .map(
            (s) =>
              `<li class="flex items-start gap-1.5 trace-step-fade-in"><span style="color: var(--cyan); font-weight: 700;">›</span><span>${escapeHtml(s)}</span></li>`
          )
          .join("");
      }
    }

    // Follow-up questions when site signals are weak
    const followUpContainer = document.getElementById("followUpContainer");
    const followUpFields = document.getElementById("followUpFields");
    const questions = brand.follow_up_questions || [];
    if (followUpContainer && followUpFields) {
      if (questions.length > 0) {
        followUpContainer.classList.remove("hidden");
        const badge = document.getElementById("signalStrengthBadge");
        if (badge) badge.textContent = `${questions.length} questions`;
        followUpFields.innerHTML = questions
          .map(
            (q, idx) => `
            <div class="p-2.5 space-y-1" style="background: var(--booth); border: var(--border-control);">
              <label class="block proof-meta-kicker proof-meta-kicker--magenta">
                0${idx + 1} // ${escapeHtml(q.topic || "Clarification")}
              </label>
              <p class="text-xs font-bold">${escapeHtml(q.question)}</p>
              <input
                type="text"
                name="${escapeHtml(q.id || `q_${idx}`)}"
                placeholder="${escapeHtml(q.placeholder || "Your preference...")}"
                class="text-xs"
              />
            </div>
          `
          )
          .join("");
      } else {
        followUpContainer.classList.add("hidden");
        followUpFields.innerHTML = "";
      }
    }

    renderLogos(filterVisibleItems(brand.logos || []));
    renderColors(filterVisibleItems(brand.colors || []));
    renderTypography(filterVisibleItems(brand.typography || []));
    renderVoice(filterVisibleItems(brand.voice || []));
    renderExamples(filterVisibleItems(brand.examples || []));
    renderRules(filterVisibleItems(brand.rules || []));
    renderLiveSpecimen(brand);

    const activeTasteSession = meta.taste_check || brand.taste_check || tasteCheckSession;
    const activeBrandSoFar = meta.brand_so_far || buildClientBrandSoFarFallback(brand);
    const activeVersions = meta.versions || brand.versions || [];
    if (activeTasteSession) {
      tasteCheckViewingIndex = Number(activeTasteSession.current_index ?? 0);
      renderTasteCheckSession(activeTasteSession, activeBrandSoFar, activeVersions);
    } else {
      renderBrandSoFarPreview(activeBrandSoFar, activeVersions);
      renderTasteVersions(activeVersions);
    }

    if (meta.fadeInSections) {
      animateSectionsFadeIn();
    }
  }

  async function fetchBrandState() {
    const res = await fetch("/api/brand");
    const data = await res.json();
    renderBrand(data.brand, data);
  }

  function openItemModal(mode, section, itemId = null) {
    modalState = { mode, section, itemId };
    const modal = document.getElementById("itemModal");
    const fieldsContainer = document.getElementById("modalDynamicFields");
    const schema = SECTION_SCHEMAS[section] || [];

    document.getElementById("modalSectionLabel").textContent = `${mode.toUpperCase()} // ${section.toUpperCase()}`;
    document.getElementById("modalTitle").textContent =
      mode === "edit" ? `Edit ${section.slice(0, -1)} & Agent Guidance` : `Add New ${section.slice(0, -1)} to Brand Home`;

    const existingItem =
      mode === "edit" && currentBrand && currentBrand[section]
        ? currentBrand[section].find((i) => i.id === itemId)
        : {};

    fieldsContainer.innerHTML = schema
      .map((field) => {
        const val = existingItem && existingItem[field.name] !== undefined ? existingItem[field.name] : "";
        if (field.type === "textarea") {
          return `
            <div>
              <label class="block proof-meta-kicker mb-1">${escapeHtml(field.label)}</label>
              <textarea
                name="${field.name}"
                rows="2"
                placeholder="${escapeHtml(field.placeholder || "")}"
                class="text-xs"
                ${field.required ? "required" : ""}
              >${escapeHtml(val)}</textarea>
            </div>
          `;
        }
        return `
          <div>
            <label class="block proof-meta-kicker mb-1">${escapeHtml(field.label)}</label>
            <input
              type="text"
              name="${field.name}"
              value="${escapeHtml(val)}"
              placeholder="${escapeHtml(field.placeholder || "")}"
              class="text-xs"
              ${field.required ? "required" : ""}
            />
          </div>
        `;
      })
      .join("");

    document.getElementById("field_agent_guidance").value = (existingItem && existingItem.agent_guidance) || "";
    document.getElementById("field_status").value = (existingItem && existingItem.status) || "accepted";
    modal.classList.remove("hidden");
  }

  function closeItemModal() {
    document.getElementById("itemModal").classList.add("hidden");
  }

  async function openExportModal() {
    const res = await fetch("/api/brand/export");
    exportPayload = await res.json();
    updateExportModalView();
    document.getElementById("exportModal").classList.remove("hidden");
  }

  let activeAudioElement = null;
  let mediaRecorder = null;
  let mediaStream = null;
  let recordedChunks = [];
  let recordStopTimer = null;
  let isRecordingVoice = false;

  function showVoiceNotice(message) {
    const globalBanner = document.getElementById("globalVoiceNoticeBanner");
    const globalText = document.getElementById("globalVoiceNoticeText");
    if (globalBanner && globalText) {
      if (message) {
        globalText.textContent = message;
        globalBanner.classList.remove("hidden");
      } else {
        globalText.textContent = "";
        globalBanner.classList.add("hidden");
      }
    }
    const checkerNotice = document.getElementById("voiceFallbackNotice");
    if (checkerNotice) {
      if (message) {
        checkerNotice.textContent = message;
        checkerNotice.classList.remove("hidden");
      } else {
        checkerNotice.textContent = "";
        checkerNotice.classList.add("hidden");
      }
    }
  }

  function playBase64WavAudio(base64Audio) {
    if (!base64Audio) return;
    const dataUri = `data:audio/wav;base64,${base64Audio}`;
    const player = document.getElementById("voiceAudioPlayer");
    if (player) {
      player.src = dataUri;
      player.classList.remove("hidden");
      player.play().catch(() => {});
      return;
    }
    if (activeAudioElement) {
      try {
        activeAudioElement.pause();
      } catch (_) {}
    }
    activeAudioElement = new Audio(dataUri);
    activeAudioElement.play().catch(() => {});
  }

  async function speakWithBrandVoice(textToSpeak, btnEl = null) {
    const cleaned = String(textToSpeak || "").trim();
    if (!cleaned) {
      showToast("No text to speak");
      return;
    }
    const origLabel = btnEl ? btnEl.textContent : null;
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = "🔊 Speaking...";
    }
    try {
      const voiceId = (currentBrand && currentBrand.voice_id) || undefined;
      const res = await fetch("/api/voice/tts", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: cleaned, voice_id: voiceId, output_format: "wav" }),
      });
      const data = await res.json();
      if (!res.ok) {
        const msg = typeof data.detail === "string" ? data.detail : "Voice playback failed";
        showVoiceNotice(msg);
        showToast(msg);
        return;
      }
      if (data.notice) {
        showVoiceNotice(data.notice);
      } else {
        showVoiceNotice(null);
      }
      if (data.audio) {
        playBase64WavAudio(data.audio);
        showToast(`Speaking with brand voice (${data.voice_id})`);
      } else {
        showToast(data.notice || "Text-only fallback (no audio generated)");
      }
    } catch (err) {
      showVoiceNotice("Network error calling Gradium TTS");
      showToast("Network error calling Gradium TTS");
    } finally {
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = origLabel;
      }
    }
  }

  function encodeAudioBufferToWavBlob(audioBuffer) {
    const targetSampleRate = 24000;
    const channelData = audioBuffer.getChannelData(0);
    const ratio = audioBuffer.sampleRate / targetSampleRate;
    const newLength = Math.max(1, Math.round(channelData.length / ratio));
    const pcm16 = new Int16Array(newLength);
    for (let i = 0; i < newLength; i++) {
      const srcIdx = Math.min(channelData.length - 1, Math.floor(i * ratio));
      const s = Math.max(-1, Math.min(1, channelData[srcIdx]));
      pcm16[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    const wavBuffer = new ArrayBuffer(44 + pcm16.length * 2);
    const view = new DataView(wavBuffer);
    const writeStr = (offset, str) => {
      for (let i = 0; i < str.length; i++) {
        view.setUint8(offset + i, str.charCodeAt(i));
      }
    };
    writeStr(0, "RIFF");
    view.setUint32(4, 36 + pcm16.length * 2, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true); // PCM
    view.setUint16(22, 1, true); // Mono
    view.setUint32(24, targetSampleRate, true);
    view.setUint32(28, targetSampleRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, "data");
    view.setUint32(40, pcm16.length * 2, true);
    let offset = 44;
    for (let i = 0; i < pcm16.length; i++, offset += 2) {
      view.setInt16(offset, pcm16[i], true);
    }
    return new Blob([wavBuffer], { type: "audio/wav" });
  }

  async function convertBlobToWavIfPossible(rawBlob) {
    if (!rawBlob || rawBlob.type === "audio/wav") return rawBlob;
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return rawBlob;
      const arrayBuf = await rawBlob.arrayBuffer();
      const ctx = new AudioCtx();
      const decoded = await ctx.decodeAudioData(arrayBuf);
      const wavBlob = encodeAudioBufferToWavBlob(decoded);
      if (ctx.close) await ctx.close();
      return wavBlob;
    } catch (_) {
      return rawBlob;
    }
  }

  async function submitSpokenDraftToApi(audioBlob = null, fallbackText = "") {
    const formData = new FormData();
    if (audioBlob) {
      if (audioBlob.size > 2 * 1024 * 1024) {
        const msg = "Recorded audio exceeds the 2 MB maximum limit.";
        showVoiceNotice(msg);
        showToast(msg);
        return;
      }
      formData.append("audio", audioBlob, "spoken_draft.wav");
    }
    if (fallbackText && fallbackText.trim()) {
      formData.append("transcript_fallback", fallbackText.trim());
    }
    if (currentBrand && currentBrand.voice_id) {
      formData.append("voice_id", currentBrand.voice_id);
    }

    const recordLabel = document.getElementById("recordVoiceLabel");
    if (recordLabel) recordLabel.textContent = "⏳ Transcribing & Checking...";

    try {
      const res = await fetch("/api/voice", {
        method: "POST",
        body: formData,
      });
      const data = await res.json();
      if (!res.ok) {
        const msg = typeof data.detail === "string" ? data.detail : "Voice check failed";
        showVoiceNotice(msg);
        showToast(msg);
        return;
      }

      if (data.notice) {
        showVoiceNotice(data.notice);
      } else {
        showVoiceNotice(null);
      }

      const resultContainer = document.getElementById("voiceDraftResultContainer");
      if (resultContainer) resultContainer.classList.remove("hidden");

      const transcriptEl = document.getElementById("voiceTranscriptText");
      if (transcriptEl) transcriptEl.textContent = data.transcript || "";

      const replyEl = document.getElementById("voiceReplyText");
      if (replyEl) replyEl.textContent = data.reply_text || "";

      const checkContentInput = document.getElementById("checkContentInput");
      if (checkContentInput && data.transcript) {
        checkContentInput.value = data.transcript;
      }

      if (data.check) {
        renderCheckResult(data.check);
      }

      if (data.audio) {
        playBase64WavAudio(data.audio);
      }
      showToast(
        data.check && data.check.passed
          ? "Spoken draft passed all brand voice rules (100/100)"
          : `Spoken draft checked (${data.check?.counts?.total_violations || 0} violation(s))`
      );
    } catch (err) {
      showVoiceNotice("Network error submitting spoken draft");
      showToast("Network error submitting spoken draft");
    } finally {
      if (recordLabel) recordLabel.textContent = "🎙 Record Spoken Pitch (Max 30s)";
    }
  }

  async function toggleVoiceRecording() {
    const recordBtn = document.getElementById("recordVoiceBtn");
    const recordLabel = document.getElementById("recordVoiceLabel");
    const recordDot = document.getElementById("recordVoiceDot");

    if (isRecordingVoice && mediaRecorder) {
      clearTimeout(recordStopTimer);
      isRecordingVoice = false;
      try {
        mediaRecorder.stop();
      } catch (_) {}
      return;
    }

    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || typeof MediaRecorder === "undefined") {
      showVoiceNotice("Browser microphone (MediaRecorder) is unavailable here. Use the text input or Upload Audio button.");
      showToast("Microphone unavailable — use text draft or file upload");
      return;
    }

    try {
      mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      recordedChunks = [];
      mediaRecorder = new MediaRecorder(mediaStream);

      mediaRecorder.addEventListener("dataavailable", (evt) => {
        if (evt.data && evt.data.size > 0) {
          recordedChunks.push(evt.data);
        }
      });

      mediaRecorder.addEventListener("stop", async () => {
        isRecordingVoice = false;
        clearTimeout(recordStopTimer);
        if (mediaStream) {
          mediaStream.getTracks().forEach((t) => t.stop());
          mediaStream = null;
        }
        if (recordDot) recordDot.style.backgroundColor = "var(--magenta-bright)";
        if (recordBtn) {
          recordBtn.classList.remove("btn-magenta");
          recordBtn.classList.add("btn-ink");
        }

        const rawBlob = new Blob(recordedChunks, { type: mediaRecorder.mimeType || "audio/webm" });
        const wavBlob = await convertBlobToWavIfPossible(rawBlob);
        const fallbackInput = document.getElementById("voiceFallbackInput");
        await submitSpokenDraftToApi(wavBlob, fallbackInput ? fallbackInput.value : "");
      });

      mediaRecorder.start();
      isRecordingVoice = true;
      if (recordLabel) recordLabel.textContent = "⏹ Stop & Check Spoken Pitch (Max 30s)";
      if (recordDot) recordDot.style.backgroundColor = "var(--yellow)";
      if (recordBtn) {
        recordBtn.classList.remove("btn-ink");
        recordBtn.classList.add("btn-magenta");
      }

      // Enforce 30 second maximum recording duration
      recordStopTimer = setTimeout(() => {
        if (isRecordingVoice && mediaRecorder) {
          showToast("Reached 30s recording cap — processing spoken draft...");
          try {
            mediaRecorder.stop();
          } catch (_) {}
        }
      }, 30000);
    } catch (err) {
      showVoiceNotice("Microphone permission denied or unavailable. Enter your spoken draft in the text field below or upload an audio clip.");
      showToast("Microphone permission unavailable");
    }
  }

  function computeExportCounts(payload, fallbackBrand) {
    const c = (payload && payload.counts) || (payload && payload.brand_json && payload.brand_json.counts) || {};
    const bj = (payload && payload.brand_json) || {};
    const sys = (payload && payload.mcp_resource && payload.mcp_resource.system) || {};
    const fb = fallbackBrand || {};

    const countSection = (sec, countKey, acceptedKey) => {
      if (typeof c[countKey] === "number" && c[countKey] > 0) return c[countKey];
      if (typeof c[acceptedKey] === "number" && c[acceptedKey] > 0) return c[acceptedKey];
      if (Array.isArray(bj[sec]) && bj[sec].length > 0) return bj[sec].length;
      if (Array.isArray(sys[sec]) && sys[sec].length > 0) return sys[sec].length;
      if (Array.isArray(fb[sec])) {
        const nonRejected = fb[sec].filter((i) => i && i.status !== "rejected");
        return nonRejected.length;
      }
      return Number(c[countKey] || c[acceptedKey] || 0);
    };

    const logos = countSection("logos", "logos", "accepted_logos");
    const colors = countSection("colors", "colors", "accepted_colors");
    const typography = countSection("typography", "typography", "accepted_typography");
    const voice = countSection("voice", "voice", "accepted_voice");
    const examples = countSection("examples", "examples", "accepted_examples");
    const rules = countSection("rules", "rules", "accepted_rules");
    const sumActive = logos + colors + typography + voice + examples + rules;
    const totalItems =
      typeof c.total_items === "number" && c.total_items > 0
        ? c.total_items
        : sumActive;

    return {
      total_items: totalItems,
      logos,
      colors,
      typography,
      voice,
      examples,
      rules,
    };
  }

  function closeExportModal() {
    const modal = document.getElementById("exportModal");
    if (modal) modal.classList.add("hidden");
  }

  function updateExportModalView() {
    if (!exportPayload) return;
    const out = document.getElementById("exportCodeOutput");
    if (activeExportTab === "markdown") {
      out.textContent = exportPayload.skill_md || exportPayload.agent_markdown || "";
    } else if (activeExportTab === "mcp_config") {
      out.textContent = JSON.stringify(
        exportPayload.mcp_client_config || {
          mcpServers: {
            "qontext-brand": {
              type: "http",
              url: `${window.location.origin}/mcp`,
            },
          },
        },
        null,
        2
      );
    } else if (activeExportTab === "brand_json") {
      out.textContent = JSON.stringify(exportPayload.brand_json || exportPayload, null, 2);
    } else if (activeExportTab === "css") {
      out.textContent = exportPayload.css_variables || "";
    } else {
      out.textContent = JSON.stringify(exportPayload.mcp_resource, null, 2);
    }
    const computed = computeExportCounts(exportPayload, currentBrand);
    document.getElementById("exportStatsLabel").textContent =
      `${computed.total_items} total brand items (${computed.logos} logos, ${computed.colors} colours, ${computed.typography} type, ${computed.voice} voice, ${computed.examples} examples, ${computed.rules} rules)`;
  }

  /* Proof sheet violation card:
     - Measured Rules (colour, font, size, banned words): labeled AUTO-FIXABLE
     - Judgement Calls (tone, hierarchy): shows Confidence score and routes < 0.60 to a person
     - Magenta for violations, Yellow highlighter on offending text, Monospace black ink code block for concrete fix */
  function renderViolationCardHtml(v) {
    const isMeasured = v.type === "measured";
    const typeLabel = isMeasured ? "MEASURED RULE" : "JUDGEMENT CALL";
    const dimLabel = v.dimension ? String(v.dimension).replace(/_/g, " ").toUpperCase() : "";
    const rawConf = typeof v.confidence === "number" ? v.confidence : (isMeasured ? 1.0 : 0.85);
    const confStr = rawConf.toFixed(2);
    const isSentToPerson = Boolean(v.routed_to_person || v.sent_to_person || rawConf < 0.6);

    const rightBadges = [];
    if (isMeasured || v.auto_fixable) {
      rightBadges.push(`<span class="status-badge status-badge-accepted">⚡ Auto-Fixable</span>`);
    } else {
      const confBadgeCls = rawConf < 0.6 ? "status-badge-rejected" : "status-badge-accepted";
      rightBadges.push(
        `<span class="status-badge ${confBadgeCls}" data-confidence="${escapeHtml(confStr)}">Confidence: ${escapeHtml(confStr)}</span>`
      );
    }
    if (isSentToPerson) {
      rightBadges.push(
        `<span class="status-badge status-badge-proposed" data-routed-to="person">👤 Sent to a Person (&lt;0.60)</span>`
      );
    } else if (v.needs_human_review) {
      rightBadges.push(`<span class="status-badge status-badge-proposed">Human Review</span>`);
    }

    return `
      <div class="proof-mark-violation space-y-2" data-finding-type="${escapeHtml(v.type || "measured")}" data-sent-to-person="${isSentToPerson ? "true" : "false"}">
        <div class="flex items-center justify-between gap-2 flex-wrap">
          <div class="flex items-center gap-1.5 flex-wrap">
            <span class="proof-mark-pill-violation">${typeLabel}</span>
            ${dimLabel ? `<span class="status-badge" style="background: var(--ink); color: var(--sheet);">${escapeHtml(dimLabel)}</span>` : ""}
            <span class="font-mono-code text-xs font-bold">${escapeHtml(v.category)}</span>
          </div>
          <div class="flex items-center gap-1.5 flex-wrap">
            ${rightBadges.join("")}
          </div>
        </div>
        <p class="text-xs">${escapeHtml(v.message)}</p>
        ${
          v.excerpt
            ? `<div class="text-xs font-mono-code">Offending text: <mark class="proof-highlighter">${escapeHtml(v.excerpt)}</mark></div>`
            : ""
        }
        <div class="code-proof-block text-xs">
          <span style="color: var(--yellow); font-weight: 700; text-transform: uppercase;">${isMeasured ? "Auto-Fix → " : "Suggested Fix → "}</span>${escapeHtml(v.fix)}
        </div>
      </div>
    `;
  }

  function updateAutoFixBeforeAfterSlider(pctValue) {
    const pct = Math.max(0, Math.min(100, Number(pctValue ?? 50)));
    const sliderInput = document.getElementById("autoFixBeforeAfterSlider");
    if (sliderInput && Number(sliderInput.value) !== pct) {
      sliderInput.value = String(pct);
    }
    const overlay = document.getElementById("autoFixAfterOverlay");
    if (overlay) {
      overlay.style.width = `${pct}%`;
    }
    const divider = document.getElementById("autoFixSplitDivider");
    if (divider) {
      divider.style.left = `${pct}%`;
    }
    const badge = document.getElementById("autoFixSliderPctBadge");
    if (badge) {
      if (pct === 0) {
        badge.textContent = "0% (Showing Before)";
      } else if (pct === 100) {
        badge.textContent = "100% (Showing After Auto-Fix)";
      } else {
        badge.textContent = `${pct}% Split`;
      }
    }
  }

  function renderCheckResult(data) {
    latestCheckResult = data;
    const container = document.getElementById("checkResultsContainer");
    if (!container) return;
    container.classList.remove("hidden");

    const scoreBadge = document.getElementById("checkScoreBadge");
    if (scoreBadge) {
      scoreBadge.textContent = `${data.score ?? 100} / 100 ${data.passed ? "PASSED" : "VIOLATIONS MARKED"}`;
      scoreBadge.className = data.passed ? "proof-mark-pill-pass" : "proof-mark-pill-violation";
    }

    const sourceBadge = document.getElementById("checkSourceBadge");
    if (sourceBadge) {
      sourceBadge.textContent = `ENGINE: ${(data.source || "heuristic").toUpperCase()} (${(data.format || "copy").toUpperCase()})`;
    }

    const measuredList = data.measured_violations || data.measured_findings || [];
    const judgementList = data.judgement_violations || data.judgement_calls || [];
    const sentToPersonList =
      data.sent_to_person ||
      data.human_review_queue ||
      judgementList.filter((v) => v.routed_to_person || v.sent_to_person || (typeof v.confidence === "number" && v.confidence < 0.6));

    const humanBadge = document.getElementById("checkHumanReviewBadge");
    if (humanBadge) {
      if (sentToPersonList.length > 0 || data.needs_human_review) {
        humanBadge.textContent =
          sentToPersonList.length > 0
            ? `👤 ${sentToPersonList.length} Sent to a Person (<0.60 Confidence)`
            : "⚠ Human Taste Review Recommended";
        humanBadge.classList.remove("hidden");
      } else {
        humanBadge.classList.add("hidden");
      }
    }

    const summaryText = document.getElementById("checkSummaryText");
    if (summaryText) {
      summaryText.textContent = data.summary || "";
    }

    const mBadge = document.getElementById("measuredCountBadge");
    if (mBadge) {
      mBadge.textContent = `${measuredList.length} auto-fixable`;
      mBadge.className = measuredList.length > 0 ? "status-badge status-badge-rejected" : "status-badge status-badge-accepted";
    }

    const jBadge = document.getElementById("judgementCountBadge");
    if (jBadge) {
      jBadge.textContent = `${judgementList.length} call(s) (${sentToPersonList.length} < 0.60)`;
      jBadge.className = judgementList.length > 0 ? "status-badge status-badge-proposed" : "status-badge status-badge-accepted";
    }

    const mContainer = document.getElementById("measuredViolationsList");
    if (mContainer) {
      mContainer.innerHTML =
        measuredList.length > 0
          ? measuredList.map(renderViolationCardHtml).join("")
          : `<div class="proof-mark-pass font-mono-code text-xs"><span class="proof-mark-pill-pass mr-2">PASS</span>All measured rules passed (colour, font, size, casing, punctuation, banned words).</div>`;
    }

    const jContainer = document.getElementById("judgementViolationsList");
    if (jContainer) {
      jContainer.innerHTML =
        judgementList.length > 0
          ? judgementList.map(renderViolationCardHtml).join("")
          : `<div class="proof-mark-pass font-mono-code text-xs"><span class="proof-mark-pill-pass mr-2">PASS</span>All judgement calls aligned (tone of voice &amp; hierarchy confidence &ge; 0.60).</div>`;
    }

    // Populate Sent to a Person (< 0.60 confidence) escalation tray
    const personQueueBox = document.getElementById("sentToPersonQueueBox");
    const personCountBadge = document.getElementById("sentToPersonCountBadge");
    const personListEl = document.getElementById("sentToPersonList");
    if (personQueueBox && personListEl) {
      if (sentToPersonList.length > 0) {
        personQueueBox.classList.remove("hidden");
        if (personCountBadge) {
          personCountBadge.textContent = `${sentToPersonList.length} sent to a person`;
        }
        personListEl.innerHTML = sentToPersonList
          .map((item) => {
            const cVal = typeof item.confidence === "number" ? item.confidence.toFixed(2) : "0.54";
            return `
              <div class="p-2.5 font-mono-code text-xs space-y-1" style="background: var(--sheet); border: var(--border-control);">
                <div class="flex items-center justify-between gap-2 flex-wrap">
                  <span class="font-bold">${escapeHtml(item.category || "Judgement Call")}</span>
                  <span class="status-badge status-badge-rejected">Confidence ${escapeHtml(cVal)} &lt; 0.60 → Sent to Person</span>
                </div>
                <p class="text-xs">${escapeHtml(item.message)}</p>
                ${item.excerpt ? `<div>Excerpt: <mark class="proof-highlighter">${escapeHtml(item.excerpt)}</mark></div>` : ""}
              </div>
            `;
          })
          .join("");
      } else {
        personQueueBox.classList.add("hidden");
        personListEl.innerHTML = "";
      }
    }

    // Populate Before / After Auto-Fix Slider
    const beforeContent = (data.auto_fix && data.auto_fix.before) || data.original_content || "";
    const afterContent = (data.auto_fix && data.auto_fix.after) || data.fixed_content || data.auto_fix_content || beforeContent;
    const autoFixChanges = (data.auto_fix && data.auto_fix.changes) || [];

    const autoFixCountPill = document.getElementById("autoFixCountPill");
    if (autoFixCountPill) {
      const count = autoFixChanges.length || measuredList.length;
      autoFixCountPill.textContent = `${count} auto-fix${count === 1 ? "" : "es"} applied`;
    }

    const beforePre = document.getElementById("checkBeforeOutputPre");
    if (beforePre) {
      beforePre.textContent = beforeContent;
    }

    const afterSliderPre = document.getElementById("checkAfterSliderPre");
    if (afterSliderPre) {
      afterSliderPre.textContent = afterContent;
    }

    const beforeVisual = document.getElementById("autoFixBeforeVisual");
    if (beforeVisual) {
      if (measuredList.length > 0) {
        beforeVisual.innerHTML =
          `<span class="proof-meta-kicker proof-meta-kicker--magenta mr-1.5">Flagged tokens:</span>` +
          measuredList
            .map((mv) => `<mark class="proof-highlighter mr-1">${escapeHtml(mv.excerpt || mv.category)}</mark>`)
            .join(" ");
      } else {
        beforeVisual.textContent = "No measured token violations in original input.";
      }
    }

    const afterVisual = document.getElementById("autoFixAfterVisual");
    if (afterVisual) {
      if (measuredList.length > 0) {
        afterVisual.innerHTML =
          `<span class="proof-meta-kicker proof-meta-kicker--pass mr-1.5">Auto-fixed tokens:</span>` +
          measuredList
            .map(
              (mv) =>
                `<span class="status-badge status-badge-accepted mr-1">${escapeHtml(
                  mv.replacement || mv.dimension || "Fixed"
                )}</span>`
            )
            .join(" ");
      } else {
        afterVisual.textContent = "All measured tokens verified on-brand.";
      }
    }

    updateAutoFixBeforeAfterSlider(50);

    const fixedPre = document.getElementById("checkFixedOutputPre");
    if (fixedPre) {
      fixedPre.textContent = afterContent;
    }
  }

  function updateIssuesFixedCounter(countToSetOrAdd, increment = false) {
    if (increment) {
      totalIssuesFixedCount += Number(countToSetOrAdd || 0);
    } else {
      totalIssuesFixedCount = Math.max(totalIssuesFixedCount, Number(countToSetOrAdd || 0));
    }
    const headerVal = document.getElementById("issuesFixedCountValue");
    if (headerVal) {
      headerVal.textContent = String(totalIssuesFixedCount);
    }
    const demoSectionBadge = document.getElementById("demoSectionIssuesBadge");
    if (demoSectionBadge) {
      demoSectionBadge.textContent = `Off-brand issues fixed: ${totalIssuesFixedCount}`;
    }
  }

  function renderDemoResult(data) {
    latestDemoResult = data;
    if (!data) return;

    const comp = data.comparison || {};
    const ctx = data.exported_context_summary || {};
    const offBrand = data.off_brand || {};
    const onBrand = data.on_brand || {};
    const fixed = data.fixed || {};

    updateIssuesFixedCounter(comp.issues_fixed_count || 0, false);

    const transitionPill = document.getElementById("demoScoreTransitionPill");
    if (transitionPill) {
      transitionPill.textContent = `Score: ${comp.score_before ?? 34} → ${comp.score_after ?? 100}`;
    }

    const elapsedBadge = document.getElementById("demoElapsedBadge");
    if (elapsedBadge) {
      elapsedBadge.textContent = `Engine: ${(data.source || "heuristic").toUpperCase()} (${data.elapsed_ms ?? 5}ms)`;
    }

    const ctxSummary = document.getElementById("demoContextTokensSummary");
    if (ctxSummary) {
      const colorsStr = (ctx.color_tokens || []).join(", ");
      const typoStr = (ctx.typography_tokens || []).join(" | ");
      const voiceStr = (ctx.voice_pillars || []).join(", ");
      ctxSummary.textContent = `Exported ${ctx.company_name || "Qontext"} context -> Colours: [${colorsStr}] • Typography: [${typoStr}] • Voice Pillars: [${voiceStr}]`;
    }

    const offScoreBadge = document.getElementById("demoOffBrandScoreBadge");
    if (offScoreBadge) {
      offScoreBadge.textContent = `${offBrand.score ?? 34} / 100 DRIFTED`;
      offScoreBadge.className = "proof-mark-pill-violation";
    }

    const offPostPre = document.getElementById("demoOffBrandPostPre");
    if (offPostPre) {
      offPostPre.textContent = offBrand.content || "";
    }

    const offViolations = offBrand.violations || [];
    const offViolationCount = document.getElementById("demoOffBrandViolationCount");
    if (offViolationCount) {
      offViolationCount.textContent = `${offViolations.length} issue(s) fixed`;
    }

    const offViolationsList = document.getElementById("demoOffBrandViolationsList");
    if (offViolationsList) {
      offViolationsList.innerHTML =
        offViolations.length > 0
          ? offViolations.map(renderViolationCardHtml).join("")
          : `<div class="proof-mark-pass font-mono-code text-xs">No violations detected.</div>`;
    }

    const onScoreBadge = document.getElementById("demoOnBrandScoreBadge");
    if (onScoreBadge) {
      onScoreBadge.textContent = `${onBrand.score ?? 100} / 100 ON-BRAND`;
      onScoreBadge.className = "proof-mark-pill-pass";
    }

    const onPostPre = document.getElementById("demoOnBrandPostPre");
    if (onPostPre) {
      onPostPre.textContent = onBrand.content || "";
    }

    const fixedScoreBadge = document.getElementById("demoFixedScoreBadge");
    if (fixedScoreBadge) {
      fixedScoreBadge.textContent = `Score: ${fixed.score ?? 100} / 100`;
    }

    const fixedPostPre = document.getElementById("demoFixedPostPre");
    if (fixedPostPre) {
      fixedPostPre.textContent = fixed.content || "";
    }

    const passedChecksEl = document.getElementById("demoPassedChecksList");
    if (passedChecksEl && onBrand.check && Array.isArray(onBrand.check.passed_checks)) {
      passedChecksEl.innerHTML = `<span class="proof-mark-pill-pass mr-2">PASS</span>${escapeHtml(
        onBrand.check.passed_checks.join(" • ")
      )}`;
    }
  }

  async function runBrandInActionDemo() {
    const btn = document.getElementById("runBrandInActionDemoBtn");
    const fmtSelect = document.getElementById("demoFormatSelect");
    const origHtml = btn ? btn.innerHTML : "";
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = `<span>⏳ Writing Launch Post &amp; Running /api/check...</span>`;
    }
    try {
      const fmt = fmtSelect ? fmtSelect.value : "copy";
      const res = await fetch("/api/demo/launch-post", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ format: fmt }),
      });
      const data = await res.json();
      if (!res.ok) {
        const msg = typeof data.detail === "string" ? data.detail : "Brand in action demo failed";
        showToast(msg);
        return;
      }
      renderDemoResult(data);
      const comp = data.comparison || {};
      showToast(
        `Brand in Action: ${comp.score_before} → ${comp.score_after} (${comp.issues_fixed_count} off-brand issues fixed)`
      );
    } catch (err) {
      showToast("Network error running Brand in Action demo");
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = origHtml;
      }
    }
  }

  function bindEvents() {
    // Section filter tabs
    document.querySelectorAll(".section-nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.getAttribute("data-section-tab");
        document.querySelectorAll(".section-nav-btn").forEach((b) => {
          b.classList.remove("is-active");
        });
        btn.classList.add("is-active");

        document.querySelectorAll(".brand-section").forEach((secEl) => {
          if (target === "all" || secEl.id === `section-${target}`) {
            secEl.classList.remove("hidden");
          } else {
            secEl.classList.add("hidden");
          }
        });
      });
    });

    // Preset selector
    const presetSelect = document.getElementById("presetSelect");
    if (presetSelect) {
      presetSelect.addEventListener("change", async (e) => {
        const presetId = e.target.value;
        if (!presetId || presetId.startsWith("custom:")) return;
        const res = await fetch(`/api/presets/${presetId}/load`, { method: "POST" });
        if (res.ok) {
          const data = await res.json();
          renderBrand(data.brand, data);
          showToast(`Loaded ${data.brand.company_name} Brand Proof Sheet`);
        }
      });
    }

    const resetBrandBtn = document.getElementById("resetBrandBtn");
    if (resetBrandBtn) {
      resetBrandBtn.addEventListener("click", async () => {
        const res = await fetch("/api/brand/reset", { method: "POST" });
        if (res.ok) {
          const data = await res.json();
          renderBrand(data.brand, data);
          showToast("Reset to Qontext (Default) Brand Proof Sheet");
        }
      });
    }

    // URL Onboarding (Live streaming steps + progressive trace + truthful GEMINI/HEURISTIC labels)
    const onboardForm = document.getElementById("onboardForm");
    const onboardErrorBanner = document.getElementById("onboardErrorBanner");
    const onboardUrlInput = document.getElementById("onboardUrlInput");

    function setOnboardInlineError(msg) {
      if (!onboardErrorBanner) return;
      if (msg) {
        onboardErrorBanner.textContent = msg;
        onboardErrorBanner.classList.remove("hidden");
      } else {
        onboardErrorBanner.textContent = "";
        onboardErrorBanner.classList.add("hidden");
      }
    }

    function waitMs(ms) {
      return new Promise((resolve) => setTimeout(resolve, ms));
    }

    async function runLiveOnboardingStream(payload) {
      // 1. Clear old trace immediately on submit
      clearAgentStepsLog();

      let appendedCount = 0;
      let completedData = null;

      const res = await fetch("/api/onboard/url/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });

      if (!res.ok) {
        let errDetail = "Onboarding failed: invalid or restricted URL";
        try {
          const errJson = await res.json();
          if (typeof errJson.detail === "string") {
            errDetail = errJson.detail;
          }
        } catch (_) {}
        const err = new Error(errDetail);
        err.isUserError = true;
        throw err;
      }

      if (res.body && typeof res.body.getReader === "function") {
        const reader = res.body.getReader();
        const decoder = new TextDecoder("utf-8");
        let buffer = "";

        const processLine = async (rawLine) => {
          const trimmed = rawLine.trim();
          if (!trimmed.startsWith("data:")) return;
          const jsonStr = trimmed.slice(5).trim();
          if (!jsonStr) return;
          let evt = null;
          try {
            evt = JSON.parse(jsonStr);
          } catch (_) {
            return;
          }
          if (evt.event === "step" && evt.step) {
            appendAgentStepLine(evt.step);
            appendedCount += 1;
            // Small visual pacing so progressive trace lines appear visibly step-by-step
            await waitMs(55);
          } else if (evt.event === "complete" && evt.data) {
            completedData = evt.data;
          } else if (evt.event === "error") {
            const err = new Error(evt.detail || "Onboarding stream error");
            err.isUserError = true;
            throw err;
          }
        };

        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split("\n");
          buffer = lines.pop() || "";
          for (const line of lines) {
            await processLine(line);
          }
        }
        if (buffer.trim()) {
          for (const line of buffer.split("\n")) {
            await processLine(line);
          }
        }
      } else {
        const text = await res.text();
        for (const line of text.split("\n")) {
          const trimmed = line.trim();
          if (!trimmed.startsWith("data:")) continue;
          try {
            const evt = JSON.parse(trimmed.slice(5).trim());
            if (evt.event === "step" && evt.step) {
              appendAgentStepLine(evt.step);
              appendedCount += 1;
              await waitMs(55);
            } else if (evt.event === "complete" && evt.data) {
              completedData = evt.data;
            }
          } catch (_) {}
        }
      }

      if (!completedData) {
        // Fallback to non-streaming endpoint if stream closed without complete event
        const fallbackRes = await fetch("/api/onboard/url", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const fallbackData = await fallbackRes.json();
        if (!fallbackRes.ok) {
          const err = new Error(
            typeof fallbackData.detail === "string"
              ? fallbackData.detail
              : "Onboarding failed: invalid or restricted URL"
          );
          err.isUserError = true;
          throw err;
        }
        completedData = fallbackData;
      }

      const finalSteps = completedData.steps || (completedData.brand && completedData.brand.agent_steps) || [];
      if (appendedCount === 0 && finalSteps.length > 0) {
        for (const stepText of finalSteps) {
          appendAgentStepLine(stepText);
          appendedCount += 1;
          await waitMs(55);
        }
      }

      renderBrand(completedData.brand, {
        ...completedData,
        preserveStepsLog: appendedCount > 0,
        fadeInSections: true,
      });

      return completedData;
    }

    if (onboardUrlInput) {
      onboardUrlInput.addEventListener("input", () => setOnboardInlineError(null));
    }

    onboardForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      setOnboardInlineError(null);
      const urlInput = document.getElementById("onboardUrlInput");
      const notesInput = document.getElementById("onboardNotesInput");
      const btn = document.getElementById("onboardSubmitBtn");
      const origText = btn.innerHTML;
      btn.disabled = true;
      btn.innerHTML = `<span>Synthesizing Brand Proof...</span>`;
      try {
        const data = await runLiveOnboardingStream({
          url: urlInput.value,
          notes: notesInput.value || null,
          fetch_live: true,
        });
        setOnboardInlineError(null);
        const mc = data.merge_counts || {};
        const srcLabel = (data.source || "heuristic").toUpperCase();
        const tasteSec = document.getElementById("section-taste-check");
        if (tasteSec && tasteSec.scrollIntoView) {
          tasteSec.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
        showToast(
          `URL scanned (${srcLabel}) → Ready for 6-question Taste Check (${mc.staged_proposed ?? 0} proposed items)`
        );
      } catch (err) {
        const errMsg = err && err.isUserError ? err.message : "Network error during onboarding";
        setOnboardInlineError(errMsg);
        showToast(errMsg);
      } finally {
        btn.disabled = false;
        btn.innerHTML = origText;
      }
    });

    // QONTEXT-17: One-Question-at-a-Time Taste Check Controls & Version History
    const jumpToTasteCheckBtn = document.getElementById("jumpToTasteCheckBtn");
    if (jumpToTasteCheckBtn) {
      jumpToTasteCheckBtn.addEventListener("click", () => {
        const tasteSec = document.getElementById("section-taste-check");
        if (tasteSec && tasteSec.scrollIntoView) {
          tasteSec.scrollIntoView({ behavior: "smooth", block: "start" });
        }
      });
    }

    const tastePrevQuestionBtn = document.getElementById("tastePrevQuestionBtn");
    if (tastePrevQuestionBtn) {
      tastePrevQuestionBtn.addEventListener("click", () => {
        if (!tasteCheckSession || !Array.isArray(tasteCheckSession.questions)) return;
        tasteCheckViewingIndex = Math.max(0, tasteCheckViewingIndex - 1);
        renderTasteCheckSession(tasteCheckSession, latestBrandSoFar, savedVersions);
      });
    }

    const tasteNextQuestionBtn = document.getElementById("tasteNextQuestionBtn");
    if (tasteNextQuestionBtn) {
      tasteNextQuestionBtn.addEventListener("click", () => {
        if (!tasteCheckSession || !Array.isArray(tasteCheckSession.questions)) return;
        tasteCheckViewingIndex = Math.min(tasteCheckSession.questions.length - 1, tasteCheckViewingIndex + 1);
        renderTasteCheckSession(tasteCheckSession, latestBrandSoFar, savedVersions);
      });
    }

    const tasteResetSessionBtn = document.getElementById("tasteResetSessionBtn");
    if (tasteResetSessionBtn) {
      tasteResetSessionBtn.addEventListener("click", async () => {
        const res = await fetch("/api/onboard/taste-check/reset", { method: "POST" });
        if (res.ok) {
          const data = await res.json();
          tasteCheckSession = data.taste_check;
          tasteCheckViewingIndex = 0;
          renderBrand(data.brand, data);
          showToast("Restarted 6-question Taste Check");
        }
      });
    }

    document.body.addEventListener("click", async (e) => {
      const choiceBtn = e.target.closest("[data-taste-choice]");
      if (choiceBtn) {
        const choiceKey = choiceBtn.getAttribute("data-taste-choice");
        if (choiceKey) {
          await submitTasteCheckChoice(choiceKey);
        }
        return;
      }

      const stepDotBtn = e.target.closest("[data-taste-step-index]");
      if (stepDotBtn) {
        const idx = Number(stepDotBtn.getAttribute("data-taste-step-index"));
        if (!Number.isNaN(idx) && tasteCheckSession) {
          tasteCheckViewingIndex = idx;
          renderTasteCheckSession(tasteCheckSession, latestBrandSoFar, savedVersions);
        }
        return;
      }

      const restoreVerBtn = e.target.closest("[data-restore-version]");
      if (restoreVerBtn) {
        const versionId = restoreVerBtn.getAttribute("data-restore-version");
        if (!versionId) return;
        const res = await fetch(`/api/brand/versions/${encodeURIComponent(versionId)}/restore`, {
          method: "POST",
        });
        if (res.ok) {
          const data = await res.json();
          renderBrand(data.brand, data);
          showToast(`Restored brand to version v${data.restored_version?.version_number || versionId}`);
        }
      }
    });

    // QONTEXT-16: Free Brand Drift Score from Any Website URL + 'Fix it' into Onboarding
    const driftScoreForm = document.getElementById("driftScoreForm");
    const driftUrlInput = document.getElementById("driftUrlInput");
    const driftErrorBanner = document.getElementById("driftErrorBanner");
    const driftFixItOnboardBtn = document.getElementById("driftFixItOnboardBtn");

    function setDriftInlineError(msg) {
      if (!driftErrorBanner) return;
      if (msg) {
        driftErrorBanner.textContent = msg;
        driftErrorBanner.classList.remove("hidden");
      } else {
        driftErrorBanner.textContent = "";
        driftErrorBanner.classList.add("hidden");
      }
    }

    function renderDriftDeviationCardHtml(dev, index) {
      const rankNum = dev.rank || index + 1;
      const isMeasured = dev.type === "measured";
      const typeLabel = isMeasured ? "MEASURED DRIFT" : "JUDGEMENT DRIFT";
      const fixNotes = `${dev.category || "Drift"}: ${dev.fix || dev.message || ""}`;
      return `
        <div class="proof-mark-violation space-y-2">
          <div class="flex items-center justify-between gap-2 flex-wrap">
            <div class="flex items-center gap-1.5 flex-wrap">
              <span class="status-badge" style="background: var(--ink); color: var(--yellow);">#0${escapeHtml(rankNum)}</span>
              <span class="proof-mark-pill-violation">${typeLabel}</span>
              <span class="font-mono-code text-xs font-bold">${escapeHtml(dev.category || "Brand Deviation")}</span>
            </div>
            <button
              type="button"
              data-drift-fix-it="${escapeHtml(fixNotes)}"
              class="btn-yellow text-xs font-mono-code"
              title="Fix this deviation by onboarding the URL into Brand Home"
            >✦ Fix it → Onboard</button>
          </div>
          <h4 class="type-section text-sm">${escapeHtml(dev.title || dev.message)}</h4>
          <p class="text-xs">${escapeHtml(dev.message)}</p>
          <div class="grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs font-mono-code">
            <div class="p-2" style="background: var(--booth); border: var(--border-hair);">
              <span class="proof-meta-kicker proof-meta-kicker--magenta block">Observed on URL</span>
              <mark class="proof-highlighter">${escapeHtml(dev.observed || dev.excerpt || "Off-brand signal")}</mark>
            </div>
            <div class="p-2" style="background: var(--booth); border: var(--border-hair);">
              <span class="proof-meta-kicker proof-meta-kicker--pass block">Stored Brand Rule</span>
              <span>${escapeHtml(dev.expected || "Stored brand token")}</span>
            </div>
          </div>
          <div class="code-proof-block text-xs">
            <span style="color: var(--yellow); font-weight: 700; text-transform: uppercase;">Fix → </span>${escapeHtml(dev.fix)}
          </div>
        </div>
      `;
    }

    function renderDriftScoreResult(data) {
      latestDriftResult = data;
      const container = document.getElementById("driftResultsContainer");
      if (!container || !data) return;
      container.classList.remove("hidden");

      const scoreValEl = document.getElementById("driftBigScoreValue");
      if (scoreValEl) {
        scoreValEl.textContent = String(data.drift_score ?? data.score ?? 0);
      }

      const sourceBadge = document.getElementById("driftSourceBadge");
      if (sourceBadge) {
        const src = String(data.source_badge || data.source || "heuristic").toUpperCase();
        sourceBadge.textContent = `SOURCE: ${src}`;
      }

      const levelBadge = document.getElementById("driftLevelBadge");
      if (levelBadge) {
        levelBadge.textContent = data.drift_label || "BRAND DRIFT";
        levelBadge.className =
          (data.drift_score ?? 50) < 35 ? "proof-mark-pill-pass" : "proof-mark-pill-violation";
      }

      const alignBadge = document.getElementById("driftAlignmentBadge");
      if (alignBadge) {
        alignBadge.textContent = `${data.alignment_score ?? 100 - (data.drift_score ?? 0)}% ALIGNED`;
      }

      const summaryEl = document.getElementById("driftSummaryText");
      if (summaryEl) {
        summaryEl.textContent = data.summary || "";
      }

      const targetBadge = document.getElementById("driftTargetUrlBadge");
      if (targetBadge) {
        targetBadge.textContent = data.url || "";
      }

      const devList = document.getElementById("driftDeviationsList");
      const deviations = data.deviations || data.top_deviations || [];
      if (devList) {
        devList.innerHTML = deviations.map((d, idx) => renderDriftDeviationCardHtml(d, idx)).join("");
      }
    }

    async function runBrandDriftScore(rawUrl) {
      setDriftInlineError(null);
      const btn = document.getElementById("driftSubmitBtn");
      const origHtml = btn ? btn.innerHTML : "";
      if (btn) {
        btn.disabled = true;
        btn.innerHTML = `<span>⏳ Auditing Brand Drift...</span>`;
      }
      try {
        const res = await fetch("/api/drift/score", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            url: rawUrl,
            fetch_live: true,
          }),
        });
        const data = await res.json();
        if (!res.ok) {
          const errMsg =
            typeof data.detail === "string"
              ? data.detail
              : "Invalid or restricted URL for brand drift score";
          setDriftInlineError(errMsg);
          showToast(errMsg);
          return null;
        }
        renderDriftScoreResult(data);
        showToast(
          `Brand Drift Score: ${data.drift_score}/100 (${(data.deviations || []).length} top deviations vs ${data.company_name})`
        );
        return data;
      } catch (err) {
        const msg = "Network error computing brand drift score";
        setDriftInlineError(msg);
        showToast(msg);
        return null;
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.innerHTML = origHtml;
        }
      }
    }

    async function triggerFixItIntoOnboarding(customNotes = null) {
      const targetUrl =
        (latestDriftResult && latestDriftResult.url) ||
        (driftUrlInput && driftUrlInput.value) ||
        "https://stripe.com";
      const defaultNotes =
        (latestDriftResult &&
          latestDriftResult.fix_it_onboarding &&
          latestDriftResult.fix_it_onboarding.payload &&
          latestDriftResult.fix_it_onboarding.payload.notes) ||
        `Fix brand drift deviations for ${targetUrl}`;
      const notesToUse = customNotes || defaultNotes;

      if (onboardUrlInput) {
        onboardUrlInput.value = targetUrl;
      }
      const onboardNotesInput = document.getElementById("onboardNotesInput");
      if (onboardNotesInput) {
        onboardNotesInput.value = notesToUse;
      }

      setOnboardInlineError(null);
      const onboardBtn = document.getElementById("onboardSubmitBtn");
      const origText = onboardBtn ? onboardBtn.innerHTML : "";
      if (onboardBtn) {
        onboardBtn.disabled = true;
        onboardBtn.innerHTML = `<span>Fixing Drift via Onboarding...</span>`;
      }
      try {
        const data = await runLiveOnboardingStream({
          url: targetUrl,
          notes: notesToUse,
          fetch_live: true,
        });
        const mc = data.merge_counts || {};
        if (latestDriftResult && Array.isArray(latestDriftResult.deviations)) {
          updateIssuesFixedCounter(latestDriftResult.deviations.length, true);
        }
        const banner = document.getElementById("proposalReviewBanner");
        if (banner && banner.scrollIntoView) {
          banner.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
        showToast(
          `Fix it → Onboarded ${targetUrl}: staged ${mc.staged_proposed ?? 0} proposed fixes for review`
        );
      } catch (err) {
        const errMsg = err && err.isUserError ? err.message : "Failed to run Fix it onboarding";
        setOnboardInlineError(errMsg);
        showToast(errMsg);
      } finally {
        if (onboardBtn) {
          onboardBtn.disabled = false;
          onboardBtn.innerHTML = origText;
        }
      }
    }

    if (driftUrlInput) {
      driftUrlInput.addEventListener("input", () => setDriftInlineError(null));
    }

    if (driftScoreForm && driftUrlInput) {
      driftScoreForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        await runBrandDriftScore(driftUrlInput.value);
      });
    }

    document.querySelectorAll("[data-drift-sample]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const sampleUrl = btn.getAttribute("data-drift-sample");
        if (driftUrlInput && sampleUrl) {
          driftUrlInput.value = sampleUrl;
          await runBrandDriftScore(sampleUrl);
        }
      });
    });

    if (driftFixItOnboardBtn) {
      driftFixItOnboardBtn.addEventListener("click", async () => {
        await triggerFixItIntoOnboarding();
      });
    }

    document.body.addEventListener("click", async (e) => {
      const fixDevBtn = e.target.closest("[data-drift-fix-it]");
      if (fixDevBtn) {
        const fixNote = fixDevBtn.getAttribute("data-drift-fix-it");
        await triggerFixItIntoOnboarding(fixNote);
      }
    });

    // Follow-up Questions Form
    const followUpForm = document.getElementById("followUpForm");
    if (followUpForm) {
      followUpForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const formData = new FormData(followUpForm);
        const answers = {};
        formData.forEach((val, key) => {
          if (String(val).trim()) {
            answers[key] = String(val).trim();
          }
        });
        const btn = document.getElementById("followUpSubmitBtn");
        const origText = btn.textContent;
        btn.disabled = true;
        btn.textContent = "Refining Proposals...";
        try {
          clearAgentStepsLog();
          const res = await fetch("/api/onboard/followup", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ answers }),
          });
          const data = await res.json();
          if (!res.ok) {
            showToast(data.detail || "Please answer at least one question");
          } else {
            const steps = data.steps || (data.brand && data.brand.agent_steps) || [];
            for (const stepText of steps) {
              appendAgentStepLine(stepText);
              await waitMs(45);
            }
            renderBrand(data.brand, {
              ...data,
              preserveStepsLog: steps.length > 0,
              fadeInSections: true,
            });
            showToast("Refined proposed items while keeping accepted brand items");
          }
        } catch (err) {
          showToast("Network error submitting follow-up answers");
        } finally {
          btn.disabled = false;
          btn.textContent = origText;
        }
      });
    }

    // Meta Edit Toggle
    const metaForm = document.getElementById("metaEditForm");
    const metaVoicePresetSelect = document.getElementById("metaVoicePresetSelect");
    const metaVoiceIdInput = document.getElementById("metaVoiceIdInput");
    if (metaVoicePresetSelect && metaVoiceIdInput) {
      metaVoicePresetSelect.addEventListener("change", () => {
        metaVoiceIdInput.value = metaVoicePresetSelect.value;
      });
    }
    const closeGlobalVoiceNoticeBtn = document.getElementById("closeGlobalVoiceNoticeBtn");
    if (closeGlobalVoiceNoticeBtn) {
      closeGlobalVoiceNoticeBtn.addEventListener("click", () => showVoiceNotice(null));
    }
    const hearBrandTaglineBtn = document.getElementById("hearBrandTaglineBtn");
    if (hearBrandTaglineBtn) {
      hearBrandTaglineBtn.addEventListener("click", () => {
        const text =
          (currentBrand && currentBrand.tagline) ||
          document.getElementById("brandTagline")?.textContent ||
          "Brand as Software";
        speakWithBrandVoice(text, hearBrandTaglineBtn);
      });
    }
    document.getElementById("editMetaToggleBtn").addEventListener("click", () => {
      metaForm.classList.toggle("hidden");
    });
    document.getElementById("cancelMetaBtn").addEventListener("click", () => {
      metaForm.classList.add("hidden");
    });
    metaForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = {
        company_name: document.getElementById("metaCompanyInput").value,
        url: document.getElementById("metaUrlInput").value,
        tagline: document.getElementById("metaTaglineInput").value,
        summary: document.getElementById("metaSummaryInput").value,
        voice_id: metaVoiceIdInput ? metaVoiceIdInput.value : undefined,
      };
      const res = await fetch("/api/brand/meta", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (res.ok) {
        const data = await res.json();
        renderBrand(data.brand);
        metaForm.classList.add("hidden");
        showToast("Saved Brand Profile & Gradium Voice");
      }
    });

    // Accept All button (header + proposal review banner)
    async function triggerAcceptAll() {
      const res = await fetch("/api/brand/accept-all", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      if (res.ok) {
        const data = await res.json();
        renderBrand(data.brand);
        showToast("All proposed items accepted into Brand Home");
      }
    }
    document.getElementById("acceptAllBtn").addEventListener("click", triggerAcceptAll);
    const bannerAcceptAllBtn = document.getElementById("bannerAcceptAllBtn");
    if (bannerAcceptAllBtn) {
      bannerAcceptAllBtn.addEventListener("click", triggerAcceptAll);
    }

    const filterProposedToggleBtn = document.getElementById("filterProposedToggleBtn");
    if (filterProposedToggleBtn) {
      filterProposedToggleBtn.addEventListener("click", () => {
        showProposedOnly = !showProposedOnly;
        filterProposedToggleBtn.textContent = showProposedOnly ? "Filter: Proposed Only" : "Filter: All Items";
        if (currentBrand) {
          renderBrand(currentBrand);
        }
      });
    }

    // Add item buttons
    document.querySelectorAll(".open-add-modal-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const section = btn.getAttribute("data-add-section");
        openItemModal("add", section, null);
      });
    });

    // Delegated card actions (Edit, Accept, Delete, Copy, Sharpen guidance)
    document.body.addEventListener("click", async (e) => {
      const editBtn = e.target.closest("[data-edit-item]");
      if (editBtn) {
        const [section, itemId] = editBtn.getAttribute("data-edit-item").split(":");
        openItemModal("edit", section, itemId);
        return;
      }

      const statusBtn = e.target.closest("[data-status-toggle]");
      if (statusBtn) {
        const [section, itemId, newStatus] = statusBtn.getAttribute("data-status-toggle").split(":");
        const isAcceptAction = newStatus === "accepted";
        const endpoint = isAcceptAction
          ? `/api/brand/${section}/${itemId}/accept`
          : `/api/brand/${section}/${itemId}`;
        const res = await fetch(endpoint, {
          method: isAcceptAction ? "POST" : "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status: newStatus }),
        });
        if (res.ok) {
          const data = await res.json();
          renderBrand(data.brand);
          showToast(`Marked ${itemId} as ${newStatus}`);
        }
        return;
      }

      const delBtn = e.target.closest("[data-reject-item], [data-delete-item]");
      if (delBtn) {
        const attrVal = delBtn.getAttribute("data-reject-item") || delBtn.getAttribute("data-delete-item") || "";
        const [section, itemId] = attrVal.split(":");
        if (!section || !itemId) return;
        const existingItem =
          currentBrand && Array.isArray(currentBrand[section])
            ? currentBrand[section].find((i) => i.id === itemId)
            : null;
        const itemLabel =
          (existingItem &&
            (existingItem.name ||
              existingItem.pillar ||
              existingItem.title ||
              existingItem.role ||
              existingItem.category)) ||
          itemId;

        const res = await fetch(`/api/brand/${section}/${itemId}`, { method: "DELETE" });
        if (res.ok) {
          const data = await res.json();
          renderBrand(data.brand);
          showToast(`Rejected "${itemLabel}" from ${section}`, {
            durationMs: 5000,
            undoLabel: "Undo",
            onUndo: async () => {
              const undoRes = await fetch(`/api/brand/${section}/${itemId}/restore`, {
                method: "POST",
              });
              if (undoRes.ok) {
                const undoData = await undoRes.json();
                renderBrand(undoData.brand);
                showToast(`Restored "${itemLabel}" to ${section}`);
              } else {
                showToast("Could not undo rejection");
              }
            },
          });
        }
        return;
      }

      const enhanceBtn = e.target.closest("[data-enhance-guidance]");
      if (enhanceBtn) {
        const [section, itemId] = enhanceBtn.getAttribute("data-enhance-guidance").split(":");
        enhanceBtn.textContent = "⏳...";
        const res = await fetch("/api/brand/guidance/enhance", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ section, item_id: itemId }),
        });
        if (res.ok) {
          const data = await res.json();
          renderBrand(data.brand);
          showToast(`Sharpened agent guidance (${data.source})`);
        }
        return;
      }

      const copyBtn = e.target.closest("[data-copy-text]");
      if (copyBtn) {
        const text = copyBtn.getAttribute("data-copy-text");
        navigator.clipboard?.writeText(text);
        showToast(`Copied ${text}`);
        return;
      }

      const speakBtn = e.target.closest("[data-speak-text]");
      if (speakBtn) {
        const text = speakBtn.getAttribute("data-speak-text");
        speakWithBrandVoice(text, speakBtn);
        return;
      }
    });

    // Modal form submission
    document.getElementById("closeItemModalBtn").addEventListener("click", closeItemModal);
    document.getElementById("cancelItemModalBtn").addEventListener("click", closeItemModal);

    document.getElementById("aiSharpenGuidanceBtn").addEventListener("click", async () => {
      if (modalState.mode === "edit" && modalState.itemId) {
        const res = await fetch("/api/brand/guidance/enhance", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            section: modalState.section,
            item_id: modalState.itemId,
            context: "Include concrete measurable rules for code & copy agents",
          }),
        });
        if (res.ok) {
          const data = await res.json();
          document.getElementById("field_agent_guidance").value = data.agent_guidance;
          renderBrand(data.brand);
          showToast("Synthesized sharper agent guidance");
        }
      } else {
        document.getElementById("field_agent_guidance").value =
          "Enforce strict token binding, sentence-case hierarchy, and zero unverified overrides before emitting output.";
      }
    });

    document.getElementById("itemModalForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const formData = new FormData(e.target);
      const payload = {};
      formData.forEach((val, key) => {
        payload[key] = val;
      });

      const url =
        modalState.mode === "edit"
          ? `/api/brand/${modalState.section}/${modalState.itemId}`
          : `/api/brand/${modalState.section}`;
      const method = modalState.mode === "edit" ? "PATCH" : "POST";

      const res = await fetch(url, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        showToast(data.detail || "Failed to save item");
        return;
      }
      renderBrand(data.brand);
      closeItemModal();
      showToast(`Saved ${modalState.section} item`);
    });

    // Export modal
    document.getElementById("openExportModalBtn").addEventListener("click", openExportModal);
    document.getElementById("closeExportModalBtn").addEventListener("click", closeExportModal);

    // Toast 5s Undo button
    const toastUndoBtn = document.getElementById("toastUndoBtn");
    if (toastUndoBtn) {
      toastUndoBtn.addEventListener("click", async () => {
        const handler = activeUndoHandler;
        activeUndoHandler = null;
        toastUndoBtn.classList.add("hidden");
        clearTimeout(window.__toastTimer);
        if (typeof handler === "function") {
          await handler();
        }
      });
    }

    // Close modals on Escape key or backdrop click
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" || e.key === "Esc") {
        const itemModal = document.getElementById("itemModal");
        const exportModal = document.getElementById("exportModal");
        if (exportModal && !exportModal.classList.contains("hidden")) {
          closeExportModal();
        }
        if (itemModal && !itemModal.classList.contains("hidden")) {
          closeItemModal();
        }
      }
    });

    ["itemModal", "exportModal"].forEach((modalId) => {
      const modalEl = document.getElementById(modalId);
      if (modalEl) {
        modalEl.addEventListener("click", (e) => {
          if (e.target === modalEl) {
            if (modalId === "exportModal") {
              closeExportModal();
            } else {
              closeItemModal();
            }
          }
        });
      }
    });

    document.querySelectorAll(".export-tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeExportTab = btn.getAttribute("data-export-tab");
        document.querySelectorAll(".export-tab-btn").forEach((b) => {
          b.className = "export-tab-btn btn-proof text-xs font-mono-code";
        });
        btn.className = "export-tab-btn btn-cyan text-xs font-mono-code";
        updateExportModalView();
      });
    });
    document.getElementById("copyExportBtn").addEventListener("click", () => {
      const text = document.getElementById("exportCodeOutput").textContent;
      navigator.clipboard?.writeText(text);
      showToast("Copied Agent Context payload to clipboard");
    });

    // Brand in Action Checker form & sample buttons
    const checkContentInput = document.getElementById("checkContentInput");
    const checkFormatSelect = document.getElementById("checkFormatSelect");
    const brandCheckForm = document.getElementById("brandCheckForm");

    const sampleBadCopyBtn = document.getElementById("sampleBadCopyBtn");
    if (sampleBadCopyBtn && checkContentInput) {
      sampleBadCopyBtn.addEventListener("click", () => {
        checkContentInput.value =
          "ARE YOU TIRED OF BRAND DRIFT? Maybe Qontext can sort of supercharge your revolutionary workflow with next-gen magic and seamless AI!";
        if (checkFormatSelect) checkFormatSelect.value = "copy";
      });
    }

    const sampleBadHtmlBtn = document.getElementById("sampleBadHtmlBtn");
    if (sampleBadHtmlBtn && checkContentInput) {
      sampleBadHtmlBtn.addEventListener("click", () => {
        checkContentInput.value =
          '<section style="background: linear-gradient(90deg, #FF00FF, #00FFFF); color: #123456; font-family: Comic Sans MS, cursive; font-size: 9px;">\n' +
          "  <h1>UNLEASH REVOLUTIONARY BRAND MAGIC!</h1>\n" +
          "  <h3>Skipped H2 Hierarchy Subhead</h3>\n" +
          "  <p>We sort of think our intuitive platform will maybe help your team build better.</p>\n" +
          "</section>";
        if (checkFormatSelect) checkFormatSelect.value = "html";
      });
    }

    // QONTEXT-18: Interactive Before / After Auto-Fix Slider Events
    const autoFixSliderInput = document.getElementById("autoFixBeforeAfterSlider");
    if (autoFixSliderInput) {
      autoFixSliderInput.addEventListener("input", (e) => {
        updateAutoFixBeforeAfterSlider(Number(e.target.value));
      });
      autoFixSliderInput.addEventListener("change", (e) => {
        updateAutoFixBeforeAfterSlider(Number(e.target.value));
      });
    }
    const sliderSetBeforeBtn = document.getElementById("sliderSetBeforeBtn");
    if (sliderSetBeforeBtn) {
      sliderSetBeforeBtn.addEventListener("click", () => updateAutoFixBeforeAfterSlider(0));
    }
    const sliderSetSplitBtn = document.getElementById("sliderSetSplitBtn");
    if (sliderSetSplitBtn) {
      sliderSetSplitBtn.addEventListener("click", () => updateAutoFixBeforeAfterSlider(50));
    }
    const sliderSetAfterBtn = document.getElementById("sliderSetAfterBtn");
    if (sliderSetAfterBtn) {
      sliderSetAfterBtn.addEventListener("click", () => updateAutoFixBeforeAfterSlider(100));
    }

    const sampleCleanBtn = document.getElementById("sampleCleanBtn");
    if (sampleCleanBtn && checkContentInput) {
      sampleCleanBtn.addEventListener("click", () => {
        const colors = (currentBrand && currentBrand.colors) || [];
        const darkHex = (colors[0] && colors[0].hex) || "#0B0C0E";
        const lightHex = (colors[1] && colors[1].hex) || "#F7F5F0";
        const headFont =
          (currentBrand && currentBrand.typography && currentBrand.typography[0] && currentBrand.typography[0].family) ||
          "Instrument Serif";
        checkContentInput.value =
          `<section style="background: ${lightHex}; color: ${darkHex}; font-family: '${headFont}', serif; border: 1px solid rgba(11,12,14,0.12); padding: 24px;">\n` +
          `  <h1>Taste codified for every agent you run.</h1>\n` +
          `  <p>Codify typographic hierarchy and token rules so every agent ships on-brand on the first pass.</p>\n` +
          `</section>`;
        if (checkFormatSelect) checkFormatSelect.value = "html";
      });
    }

    if (brandCheckForm && checkContentInput) {
      brandCheckForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const btn = document.getElementById("runCheckSubmitBtn");
        const origText = btn.textContent;
        btn.disabled = true;
        btn.textContent = "Checking Brand Rules & Judgement...";
        try {
          const res = await fetch("/check", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              content: checkContentInput.value,
              format: checkFormatSelect ? checkFormatSelect.value : "auto",
            }),
          });
          const data = await res.json();
          if (!res.ok) {
            showToast(typeof data.detail === "string" ? data.detail : "Check failed");
          } else {
            renderCheckResult(data);
            if (data.counts && data.counts.total_violations > 0) {
              updateIssuesFixedCounter(data.counts.total_violations, true);
            }
            showToast(
              data.passed
                ? "Artifact passed all brand checks (100/100)"
                : `Marked ${data.counts?.total_violations || 0} brand violation(s) on proof`
            );
          }
        } catch (err) {
          showToast("Network error running brand check");
        } finally {
          btn.disabled = false;
          btn.textContent = origText;
        }
      });
    }

    const applyFixedContentBtn = document.getElementById("applyFixedContentBtn");
    if (applyFixedContentBtn && checkContentInput) {
      applyFixedContentBtn.addEventListener("click", () => {
        if (latestCheckResult && latestCheckResult.fixed_content) {
          checkContentInput.value = latestCheckResult.fixed_content;
          showToast("Applied suggested fixes to editor");
        }
      });
    }

    const copyFixedContentBtn = document.getElementById("copyFixedContentBtn");
    if (copyFixedContentBtn) {
      copyFixedContentBtn.addEventListener("click", () => {
        const text = document.getElementById("checkFixedOutputPre")?.textContent || "";
        navigator.clipboard?.writeText(text);
        showToast("Copied fixed output to clipboard");
      });
    }

    const hearFixedContentBtn = document.getElementById("hearFixedContentBtn");
    if (hearFixedContentBtn) {
      hearFixedContentBtn.addEventListener("click", () => {
        const text = document.getElementById("checkFixedOutputPre")?.textContent || "";
        speakWithBrandVoice(text, hearFixedContentBtn);
      });
    }

    // Gradium Spoken Draft Controls
    const recordVoiceBtn = document.getElementById("recordVoiceBtn");
    if (recordVoiceBtn) {
      recordVoiceBtn.addEventListener("click", () => {
        toggleVoiceRecording();
      });
    }

    const voiceAudioFileInput = document.getElementById("voiceAudioFileInput");
    if (voiceAudioFileInput) {
      voiceAudioFileInput.addEventListener("change", async (e) => {
        const file = e.target.files && e.target.files[0];
        if (!file) return;
        const fallbackInput = document.getElementById("voiceFallbackInput");
        await submitSpokenDraftToApi(file, fallbackInput ? fallbackInput.value : "");
        voiceAudioFileInput.value = "";
      });
    }

    const runVoiceTextFallbackBtn = document.getElementById("runVoiceTextFallbackBtn");
    if (runVoiceTextFallbackBtn) {
      runVoiceTextFallbackBtn.addEventListener("click", async () => {
        const fallbackInput = document.getElementById("voiceFallbackInput");
        const textVal = (fallbackInput && fallbackInput.value) || (checkContentInput && checkContentInput.value) || "";
        if (!textVal.trim()) {
          showToast("Enter a pitch draft or record audio first");
          return;
        }
        await submitSpokenDraftToApi(null, textVal.trim());
      });
    }

    const hearTranscriptBtn = document.getElementById("hearTranscriptBtn");
    if (hearTranscriptBtn) {
      hearTranscriptBtn.addEventListener("click", () => {
        const text = document.getElementById("voiceTranscriptText")?.textContent || "";
        speakWithBrandVoice(text, hearTranscriptBtn);
      });
    }

    const hearReplyBtn = document.getElementById("hearReplyBtn");
    if (hearReplyBtn) {
      hearReplyBtn.addEventListener("click", () => {
        const text = document.getElementById("voiceReplyText")?.textContent || "";
        speakWithBrandVoice(text, hearReplyBtn);
      });
    }

    // QONTEXT-7: Brand in Action Demo Controls
    const runDemoBtn = document.getElementById("runBrandInActionDemoBtn");
    if (runDemoBtn) {
      runDemoBtn.addEventListener("click", () => {
        runBrandInActionDemo();
      });
    }

    const issuesFixedCounterBadge = document.getElementById("issuesFixedCounterBadge");
    if (issuesFixedCounterBadge) {
      issuesFixedCounterBadge.addEventListener("click", () => {
        const demoTabBtn = document.querySelector('[data-section-tab="demo"]');
        if (demoTabBtn) {
          demoTabBtn.click();
        }
        const demoSec = document.getElementById("section-demo");
        if (demoSec && demoSec.scrollIntoView) {
          demoSec.scrollIntoView({ behavior: "smooth", block: "start" });
        }
        runBrandInActionDemo();
      });
    }

    const hearDemoOnBrandBtn = document.getElementById("hearDemoOnBrandBtn");
    if (hearDemoOnBrandBtn) {
      hearDemoOnBrandBtn.addEventListener("click", () => {
        const text = document.getElementById("demoOnBrandPostPre")?.textContent || "";
        speakWithBrandVoice(text, hearDemoOnBrandBtn);
      });
    }

    const copyDemoOnBrandBtn = document.getElementById("copyDemoOnBrandBtn");
    if (copyDemoOnBrandBtn) {
      copyDemoOnBrandBtn.addEventListener("click", () => {
        const text = document.getElementById("demoOnBrandPostPre")?.textContent || "";
        navigator.clipboard?.writeText(text);
        showToast("Copied on-brand launch post to clipboard");
      });
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    bindEvents();
    fetchBrandState();
  });
})();