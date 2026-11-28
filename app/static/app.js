(() => {
  let currentBrand = null;
  let exportPayload = null;
  let activeExportTab = "markdown";
  let showProposedOnly = false;
  let modalState = {
    mode: "edit", // "edit" | "add"
    section: "colors",
    itemId: null,
  };

  const SECTION_SCHEMAS = {
    logos: [
      { name: "name", label: "Logo / Mark Title", type: "text", placeholder: "Primary Geometric Glyph", required: true },
      { name: "variant", label: "Lockup Variant", type: "text", placeholder: "Primary Mark (Dark on Light)", required: true },
      { name: "background", label: "Recommended Surface Hex", type: "text", placeholder: "#F7F5F0", required: true },
      { name: "clearspace", label: "Clearspace & Minimum Size Rule", type: "text", placeholder: "Minimum 16px clearspace; min height 24px", required: true },
      { name: "usage", label: "Placement & Surface Usage", type: "textarea", placeholder: "Primary navigation header and light editorial mastheads." },
      { name: "svg", label: "Inline SVG Markup (optional)", type: "textarea", placeholder: "<svg viewBox=\"0 0 64 64\">...</svg>" },
    ],
    colors: [
      { name: "name", label: "Swatch Name", type: "text", placeholder: "Signal Vermilion", required: true },
      { name: "hex", label: "Hex Code (#RRGGBB)", type: "text", placeholder: "#FF4F1F", required: true },
      { name: "role", label: "Functional Role", type: "text", placeholder: "Brand Accent / Interactive Trigger", required: true },
      { name: "usage", label: "Design System Usage", type: "textarea", placeholder: "Use sparingly (<8% viewport) for primary CTAs." },
    ],
    typography: [
      { name: "role", label: "Typographic Role", type: "text", placeholder: "Display & Headlines", required: true },
      { name: "family", label: "Font Family", type: "text", placeholder: "Instrument Serif", required: true },
      { name: "fallback", label: "CSS Fallback Stack", type: "text", placeholder: "Georgia, serif", required: true },
      { name: "weight", label: "Approved Weights", type: "text", placeholder: "400 / 600", required: true },
      { name: "scale", label: "Size / Line-Height / Tracking Scale", type: "text", placeholder: "3.25rem / 1.06 line-height / -0.025em tracking", required: true },
      { name: "usage", label: "Application Context", type: "textarea", placeholder: "Hero statements and editorial section headers." },
    ],
    voice: [
      { name: "pillar", label: "Voice Pillar Title", type: "text", placeholder: "Architectural Clarity", required: true },
      { name: "description", label: "Voice Principle & Cadence", type: "textarea", placeholder: "Speak with the precision of a principal designer and systems engineer.", required: true },
      { name: "example", label: "Canonical Copy Benchmark", type: "textarea", placeholder: "Codify typographic hierarchy so every agent ships on-brand.", required: true },
    ],
    examples: [
      { name: "title", label: "Exemplar Title", type: "text", placeholder: "Hero Section — Landing Page Masthead", required: true },
      { name: "category", label: "Artifact Category", type: "text", placeholder: "Landing Page UI / Editorial Copy", required: true },
      { name: "description", label: "Why This Exemplifies the Brand", type: "textarea", placeholder: "Combines serif headline, monospace badge, and Warm Alabaster surface.", required: true },
      { name: "snippet", label: "Reference HTML or Copy Snippet", type: "textarea", placeholder: "<section>...</section>", required: true },
    ],
    rules: [
      { name: "category", label: "Guardrail Domain", type: "text", placeholder: "Typography / Colour / Voice / Layout", required: true },
      { name: "do", label: "DO (Mandatory Pattern)", type: "textarea", placeholder: "Pair high-contrast editorial serif headlines with monospace specs.", required: true },
      { name: "dont", label: "DON'T (Strictly Prohibited)", type: "textarea", placeholder: "Never set headlines in ALL CAPS or use neon gradients.", required: true },
    ],
  };

  function showToast(msg) {
    const el = document.getElementById("toastBanner");
    if (!el) return;
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(window.__toastTimer);
    window.__toastTimer = setTimeout(() => {
      el.classList.add("hidden");
    }, 2800);
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  const DEFAULT_LOGO_SVG =
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="none"><rect x="8" y="8" width="48" height="48" rx="12" fill="#0B0C0E"/><circle cx="32" cy="32" r="12" stroke="#FF4F1F" stroke-width="4"/></svg>';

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
    return `<span class="font-mono-code text-[10px] uppercase px-2 py-0.5 rounded-full font-medium ${cls}">${escapeHtml(st)}</span>`;
  }

  function filterVisibleItems(items) {
    if (!showProposedOnly) return items;
    return (items || []).filter((item) => item.status === "proposed");
  }

  function actionFooterHtml(section, item) {
    const isAccepted = item.status === "accepted";
    const acceptLabel = isAccepted ? "✓ Accepted" : "✓ Accept";
    const acceptCls = isAccepted
      ? "border-emerald-700/40 bg-emerald-700 text-white"
      : "border-emerald-600/30 bg-emerald-50 hover:bg-emerald-100 text-emerald-900";
    return `
      <div class="mt-4 pt-3 border-t border-[#0B0C0E]/10 flex items-center justify-between gap-2">
        <div class="flex items-center gap-1.5">
          <button
            data-status-toggle="${section}:${item.id}:accepted"
            class="px-2 py-1 rounded text-[11px] font-mono-code border ${acceptCls} transition"
            title="Accept into active agent system"
          >${acceptLabel}</button>
          <button
            data-edit-item="${section}:${item.id}"
            class="px-2.5 py-1 rounded text-[11px] font-mono-code border border-[#0B0C0E]/20 hover:border-[#0B0C0E] bg-[#F7F5F0] text-[#0B0C0E] transition"
          >✎ Edit + Guidance</button>
        </div>
        <button
          data-delete-item="${section}:${item.id}"
          class="px-2 py-1 rounded text-[11px] font-mono-code text-rose-700 hover:bg-rose-50 transition"
          title="Delete item"
        >✕</button>
      </div>
    `;
  }

  function agentGuidanceBlockHtml(section, item) {
    return `
      <div class="agent-guidance-box rounded-lg p-3 mt-3">
        <div class="flex items-center justify-between mb-1">
          <span class="font-mono-code text-[10px] uppercase tracking-wider text-[#FF4F1F] font-semibold">⚡ Guidance for Agents</span>
          <button
            data-enhance-guidance="${section}:${item.id}"
            class="font-mono-code text-[10px] text-amber-300 hover:underline"
            title="Synthesize sharper agent rules"
          >✦ Sharpen</button>
        </div>
        <p class="text-xs text-gray-200 leading-relaxed font-mono-code">${escapeHtml(item.agent_guidance || "Follow brand token specs.")}</p>
      </div>
    `;
  }

  function renderLogos(logos) {
    const container = document.getElementById("logosGrid");
    if (!container) return;
    container.innerHTML = logos
      .map((item) => {
        const bg = item.background || "#F7F5F0";
        const dataUri = svgToDataUri(item.svg);
        return `
          <article class="card-structural rounded-xl p-5 flex flex-col justify-between">
            <div>
              <div
                class="logo-preview-frame h-32 rounded-lg border border-[#0B0C0E]/15 flex items-center justify-center mb-4 relative overflow-hidden"
                style="background-color: ${escapeHtml(bg)};"
              >
                <img
                  src='${escapeHtml(dataUri)}'
                  alt="${escapeHtml(item.name || "Brand Logo")}"
                  class="logo-preview-img"
                />
                <span class="absolute bottom-2 right-2 font-mono-code text-[10px] px-1.5 py-0.5 rounded bg-black/70 text-white">${escapeHtml(bg)}</span>
              </div>
              <div class="flex items-start justify-between gap-2">
                <div>
                  <span class="font-mono-code text-[10px] uppercase text-[#5C6068]">${escapeHtml(item.variant)}</span>
                  <h3 class="font-semibold text-base text-[#0B0C0E]">${escapeHtml(item.name)}</h3>
                </div>
                ${statusBadgeHtml(item.status)}
              </div>
              <p class="text-xs text-[#5C6068] mt-2">${escapeHtml(item.usage)}</p>
              <div class="mt-2 px-2.5 py-1.5 rounded bg-[#F7F5F0] border border-[#0B0C0E]/10 font-mono-code text-[11px] text-[#0B0C0E]">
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
          <article class="card-structural rounded-xl p-5 flex flex-col justify-between">
            <div>
              <div class="h-24 rounded-lg border border-[#0B0C0E]/15 mb-4 flex items-end justify-between p-3" style="background-color: ${escapeHtml(item.hex)};">
                <span class="font-mono-code text-xs px-2 py-0.5 rounded bg-black/75 text-white">${escapeHtml(item.hex)}</span>
                <button
                  data-copy-text="${escapeHtml(item.hex)}"
                  class="font-mono-code text-[10px] px-2 py-0.5 rounded bg-white/90 text-[#0B0C0E] hover:bg-white transition"
                >Copy Hex</button>
              </div>
              <div class="flex items-start justify-between gap-2">
                <div>
                  <span class="font-mono-code text-[10px] uppercase text-[#5C6068]">${escapeHtml(item.role)}</span>
                  <h3 class="font-semibold text-base text-[#0B0C0E]">${escapeHtml(item.name)}</h3>
                </div>
                ${statusBadgeHtml(item.status)}
              </div>
              <p class="text-xs text-[#5C6068] mt-2">${escapeHtml(item.usage)}</p>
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
          <article class="card-structural rounded-xl p-5 flex flex-col justify-between">
            <div>
              <div class="flex items-start justify-between gap-2 mb-3">
                <div>
                  <span class="font-mono-code text-[10px] uppercase text-[#FF4F1F]">${escapeHtml(item.role)}</span>
                  <h3 class="font-semibold text-lg text-[#0B0C0E]">${escapeHtml(item.family)}</h3>
                </div>
                ${statusBadgeHtml(item.status)}
              </div>

              <div class="p-4 rounded-lg bg-[#F7F5F0] border border-[#0B0C0E]/10 mb-3">
                <p class="text-xl text-[#0B0C0E] truncate" style="font-family: '${escapeHtml(item.family)}', ${escapeHtml(item.fallback)};">
                  Taste codified for every agent you run.
                </p>
                <div class="mt-2 flex flex-wrap gap-2 font-mono-code text-[11px] text-[#5C6068]">
                  <span>Weight: ${escapeHtml(item.weight)}</span>
                  <span>•</span>
                  <span>Scale: ${escapeHtml(item.scale)}</span>
                </div>
              </div>

              <p class="text-xs text-[#5C6068]">${escapeHtml(item.usage)}</p>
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
          <article class="card-structural rounded-xl p-5 flex flex-col justify-between">
            <div>
              <div class="flex items-start justify-between gap-2 mb-2">
                <div>
                  <span class="font-mono-code text-[10px] uppercase text-[#FF4F1F]">Voice Pillar</span>
                  <h3 class="font-editorial text-2xl text-[#0B0C0E]">${escapeHtml(item.pillar)}</h3>
                </div>
                <div class="flex items-center gap-1.5">
                  <button
                    type="button"
                    data-speak-text="${escapeHtml(item.example)}"
                    class="px-2 py-0.5 rounded text-[11px] font-mono-code bg-[#0B0C0E] hover:bg-[#22252A] text-[#F7F5F0] transition"
                    title="Hear this tone-of-voice example with the brand's Gradium voice"
                  >🔊 Hear it</button>
                  ${statusBadgeHtml(item.status)}
                </div>
              </div>
              <p class="text-xs text-[#5C6068] leading-relaxed">${escapeHtml(item.description)}</p>
              <blockquote class="mt-3 p-3 rounded-lg bg-[#F7F5F0] border-l-2 border-[#0B0C0E] text-xs italic text-[#0B0C0E]">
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
          <article class="card-structural rounded-xl p-5 flex flex-col justify-between">
            <div>
              <div class="flex items-start justify-between gap-2 mb-2">
                <div>
                  <span class="font-mono-code text-[10px] uppercase px-2 py-0.5 rounded bg-[#F7F5F0] text-[#0B0C0E] border border-[#0B0C0E]/15">${escapeHtml(item.category)}</span>
                  <h3 class="font-semibold text-base text-[#0B0C0E] mt-1.5">${escapeHtml(item.title)}</h3>
                </div>
                <div class="flex items-center gap-1.5">
                  <button
                    type="button"
                    data-speak-text="${escapeHtml(item.snippet)}"
                    class="px-2 py-0.5 rounded text-[11px] font-mono-code bg-[#0B0C0E] hover:bg-[#22252A] text-[#F7F5F0] transition"
                    title="Hear this copy example with the brand's Gradium voice"
                  >🔊 Hear it</button>
                  ${statusBadgeHtml(item.status)}
                </div>
              </div>
              <p class="text-xs text-[#5C6068] mb-3">${escapeHtml(item.description)}</p>
              <pre class="p-3 rounded-lg bg-[#141619] text-emerald-300 font-mono-code text-[11px] overflow-x-auto whitespace-pre-wrap leading-relaxed">${escapeHtml(item.snippet)}</pre>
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
          <article class="card-structural rounded-xl p-5 flex flex-col justify-between">
            <div>
              <div class="flex items-start justify-between gap-2 mb-3">
                <span class="font-mono-code text-xs uppercase font-semibold px-2.5 py-0.5 rounded bg-[#0B0C0E] text-white">${escapeHtml(item.category)}</span>
                ${statusBadgeHtml(item.status)}
              </div>
              <div class="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <div class="p-3 rounded-lg bg-emerald-50/80 border border-emerald-600/20">
                  <span class="font-mono-code text-[10px] uppercase font-bold text-emerald-800">✓ DO</span>
                  <p class="text-xs text-emerald-950 mt-1 leading-relaxed">${escapeHtml(item.do)}</p>
                </div>
                <div class="p-3 rounded-lg bg-rose-50/80 border border-rose-600/20">
                  <span class="font-mono-code text-[10px] uppercase font-bold text-rose-800">✕ DON'T</span>
                  <p class="text-xs text-rose-950 mt-1 leading-relaxed">${escapeHtml(item.dont)}</p>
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

  function renderLiveSpecimen(brand) {
    const container = document.getElementById("liveSpecimenPreview");
    if (!container || !brand) return;

    const colors = brand.colors || [];
    const darkHex = (colors[0] && colors[0].hex) || "#0B0C0E";
    const lightHex = (colors[1] && colors[1].hex) || "#F7F5F0";
    const accentHex = (colors[2] && colors[2].hex) || "#FF4F1F";
    const headFont = (brand.typography && brand.typography[0] && brand.typography[0].family) || "Instrument Serif";
    const voiceSample = (brand.voice && brand.voice[0] && brand.voice[0].example) || brand.tagline;
    const logoSvg = (brand.logos && brand.logos[0] && brand.logos[0].svg) || "";
    const logoDataUri = svgToDataUri(logoSvg);

    container.style.backgroundColor = lightHex;
    container.style.color = darkHex;

    container.innerHTML = `
      <div class="space-y-3">
        <div class="flex items-center justify-between">
          <div class="w-8 h-8 flex items-center justify-center overflow-hidden rounded">
            <img src='${escapeHtml(logoDataUri)}' alt="${escapeHtml(brand.company_name || "Brand")}" class="w-full h-full object-contain" />
          </div>
          <span class="font-mono-code text-[10px] uppercase px-2 py-0.5 rounded" style="background:${darkHex};color:${lightHex}">
            ${escapeHtml(brand.company_name)}
          </span>
        </div>
        <h4 class="text-xl leading-snug" style="font-family:'${escapeHtml(headFont)}', Georgia, serif;">
          ${escapeHtml(brand.tagline)}
        </h4>
        <p class="text-xs opacity-80 leading-relaxed">${escapeHtml(voiceSample)}</p>
        <div class="pt-2 flex items-center justify-between">
          <span class="inline-block px-3 py-1.5 rounded text-xs font-medium text-white" style="background:${accentHex}">
            Primary Agent Trigger
          </span>
          <div class="flex items-center gap-1">
            ${colors
              .slice(0, 4)
              .map(
                (c) =>
                  `<span class="w-4 h-4 rounded-full border border-black/20" style="background:${escapeHtml(c.hex)}" title="${escapeHtml(c.name)}"></span>`
              )
              .join("")}
          </div>
        </div>
      </div>
    `;
  }

  function renderBrand(brand, meta = {}) {
    currentBrand = brand;
    document.getElementById("brandCompanyName").textContent = brand.company_name || "Brand";
    document.getElementById("brandTagline").textContent = brand.tagline || "";
    document.getElementById("brandSummary").textContent = brand.summary || "";

    const urlLink = document.getElementById("brandUrlLink");
    urlLink.textContent = brand.url || "https://qontext.ai";
    urlLink.href = brand.url || "https://qontext.ai";

    const sourceBadge = document.getElementById("brandSourceBadge");
    sourceBadge.textContent = `SOURCE: ${(brand.onboarding_source || "seed").toUpperCase()}`;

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

    // Agent steps
    const stepsList = document.getElementById("agentStepsList");
    if (stepsList) {
      const steps = brand.agent_steps || [];
      stepsList.innerHTML = steps.map((s) => `<li class="flex items-start gap-1.5"><span class="text-[#FF4F1F]">›</span><span>${escapeHtml(s)}</span></li>`).join("");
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
            <div class="p-2.5 rounded-lg bg-[#F7F5F0] border border-[#0B0C0E]/15 space-y-1">
              <label class="block font-mono-code text-[10px] uppercase text-[#FF4F1F] font-semibold">
                0${idx + 1} // ${escapeHtml(q.topic || "Clarification")}
              </label>
              <p class="text-[11px] text-[#0B0C0E] font-medium leading-snug">${escapeHtml(q.question)}</p>
              <input
                type="text"
                name="${escapeHtml(q.id || `q_${idx}`)}"
                placeholder="${escapeHtml(q.placeholder || "Your preference...")}"
                class="w-full px-2.5 py-1.5 text-xs bg-white border border-[#0B0C0E]/20 rounded focus:outline-none focus:border-[#FF4F1F]"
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

    if (typeof meta.gemini_configured === "boolean") {
      const dot = document.getElementById("geminiDot");
      const txt = document.getElementById("geminiStatusText");
      if (meta.gemini_configured) {
        dot.className = "w-2 h-2 rounded-full bg-emerald-500";
        txt.textContent = `Gemini (${meta.gemini_model || "gemini-3.8-flash"}) Active`;
      } else {
        dot.className = "w-2 h-2 rounded-full bg-amber-500";
        txt.textContent = "Heuristic Engine (Set GEMINI_API_KEY for Live LLM)";
      }
    }

    renderLogos(filterVisibleItems(brand.logos || []));
    renderColors(filterVisibleItems(brand.colors || []));
    renderTypography(filterVisibleItems(brand.typography || []));
    renderVoice(filterVisibleItems(brand.voice || []));
    renderExamples(filterVisibleItems(brand.examples || []));
    renderRules(filterVisibleItems(brand.rules || []));
    renderLiveSpecimen(brand);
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
              <label class="block font-mono-code text-[11px] uppercase text-[#5C6068] mb-1">${escapeHtml(field.label)}</label>
              <textarea
                name="${field.name}"
                rows="2"
                placeholder="${escapeHtml(field.placeholder || "")}"
                class="w-full px-3 py-2 text-xs bg-white border border-[#0B0C0E]/20 rounded-lg focus:outline-none focus:border-[#0B0C0E]"
                ${field.required ? "required" : ""}
              >${escapeHtml(val)}</textarea>
            </div>
          `;
        }
        return `
          <div>
            <label class="block font-mono-code text-[11px] uppercase text-[#5C6068] mb-1">${escapeHtml(field.label)}</label>
            <input
              type="text"
              name="${field.name}"
              value="${escapeHtml(val)}"
              placeholder="${escapeHtml(field.placeholder || "")}"
              class="w-full px-3 py-2 text-xs bg-white border border-[#0B0C0E]/20 rounded-lg focus:outline-none focus:border-[#0B0C0E]"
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
        if (recordDot) recordDot.className = "w-2.5 h-2.5 rounded-full bg-[#FF4F1F]";
        if (recordBtn) recordBtn.classList.remove("bg-rose-700");

        const rawBlob = new Blob(recordedChunks, { type: mediaRecorder.mimeType || "audio/webm" });
        const wavBlob = await convertBlobToWavIfPossible(rawBlob);
        const fallbackInput = document.getElementById("voiceFallbackInput");
        await submitSpokenDraftToApi(wavBlob, fallbackInput ? fallbackInput.value : "");
      });

      mediaRecorder.start();
      isRecordingVoice = true;
      if (recordLabel) recordLabel.textContent = "⏹ Stop & Check Spoken Pitch (Max 30s)";
      if (recordDot) recordDot.className = "w-2.5 h-2.5 rounded-full bg-emerald-400 animate-ping";
      if (recordBtn) recordBtn.classList.add("bg-rose-700");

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

  function updateExportModalView() {
    if (!exportPayload) return;
    const out = document.getElementById("exportCodeOutput");
    if (activeExportTab === "markdown") {
      out.textContent = exportPayload.skill_md || exportPayload.agent_markdown || "";
    } else if (activeExportTab === "brand_json") {
      out.textContent = JSON.stringify(exportPayload.brand_json || exportPayload, null, 2);
    } else if (activeExportTab === "css") {
      out.textContent = exportPayload.css_variables || "";
    } else {
      out.textContent = JSON.stringify(exportPayload.mcp_resource, null, 2);
    }
    const c = exportPayload.counts || {};
    document.getElementById("exportStatsLabel").textContent =
      `${c.total_items || 0} total brand items (${c.accepted_logos || 0} logos, ${c.accepted_colors || 0} colours, ${c.accepted_typography || 0} type, ${c.accepted_voice || 0} voice, ${c.accepted_examples || 0} examples, ${c.accepted_rules || 0} rules)`;
  }

  function renderViolationCardHtml(v) {
    const isMeasured = v.type === "measured";
    const borderCls = isMeasured ? "border-rose-600/30 bg-white" : "border-amber-600/30 bg-white";
    const pillCls = isMeasured
      ? "bg-rose-100 text-rose-900 border-rose-300"
      : "bg-amber-100 text-amber-900 border-amber-300";
    const typeLabel = isMeasured ? "MEASURED RULE" : "JUDGEMENT CALL";
    const humanTag = v.needs_human_review
      ? `<span class="font-mono-code text-[10px] px-1.5 py-0.5 rounded bg-amber-500 text-black font-semibold">Human Review</span>`
      : "";
    return `
      <div class="p-3.5 rounded-lg border ${borderCls} space-y-2 shadow-xs">
        <div class="flex items-center justify-between gap-2 flex-wrap">
          <div class="flex items-center gap-1.5 flex-wrap">
            <span class="font-mono-code text-[10px] uppercase px-2 py-0.5 rounded border font-semibold ${pillCls}">${typeLabel}</span>
            <span class="font-mono-code text-[11px] font-semibold text-[#0B0C0E]">${escapeHtml(v.category)}</span>
          </div>
          ${humanTag}
        </div>
        <p class="text-xs text-[#0B0C0E] leading-relaxed">${escapeHtml(v.message)}</p>
        ${
          v.excerpt
            ? `<div class="px-2.5 py-1.5 rounded bg-[#F7F5F0] border border-[#0B0C0E]/10 font-mono-code text-[11px] text-rose-800 truncate">Excerpt: ${escapeHtml(v.excerpt)}</div>`
            : ""
        }
        <div class="p-2.5 rounded bg-[#0F1115] text-emerald-300 font-mono-code text-[11px] leading-relaxed">
          <span class="text-[#FF4F1F] uppercase font-semibold">Fix → </span>${escapeHtml(v.fix)}
        </div>
      </div>
    `;
  }

  function renderCheckResult(data) {
    latestCheckResult = data;
    const container = document.getElementById("checkResultsContainer");
    if (!container) return;
    container.classList.remove("hidden");

    const scoreBadge = document.getElementById("checkScoreBadge");
    if (scoreBadge) {
      scoreBadge.textContent = `${data.score ?? 100} / 100 ${data.passed ? "PASSED" : "NEEDS FIXES"}`;
      scoreBadge.className = data.passed
        ? "font-mono-code text-xs uppercase px-2.5 py-0.5 rounded font-semibold bg-emerald-400 text-black"
        : "font-mono-code text-xs uppercase px-2.5 py-0.5 rounded font-semibold bg-[#FF4F1F] text-white";
    }

    const sourceBadge = document.getElementById("checkSourceBadge");
    if (sourceBadge) {
      sourceBadge.textContent = `ENGINE: ${(data.source || "heuristic").toUpperCase()} (${(data.format || "copy").toUpperCase()})`;
    }

    const humanBadge = document.getElementById("checkHumanReviewBadge");
    if (humanBadge) {
      if (data.needs_human_review) {
        humanBadge.classList.remove("hidden");
      } else {
        humanBadge.classList.add("hidden");
      }
    }

    const summaryText = document.getElementById("checkSummaryText");
    if (summaryText) {
      summaryText.textContent = data.summary || "";
    }

    const measuredList = data.measured_violations || [];
    const judgementList = data.judgement_violations || [];

    const mBadge = document.getElementById("measuredCountBadge");
    if (mBadge) mBadge.textContent = `${measuredList.length} violation(s)`;

    const jBadge = document.getElementById("judgementCountBadge");
    if (jBadge) jBadge.textContent = `${judgementList.length} call(s)`;

    const mContainer = document.getElementById("measuredViolationsList");
    if (mContainer) {
      mContainer.innerHTML =
        measuredList.length > 0
          ? measuredList.map(renderViolationCardHtml).join("")
          : `<div class="p-3 rounded-lg bg-emerald-50 border border-emerald-600/20 text-emerald-900 font-mono-code text-xs">✓ All measured rules passed (hex palette, font families, casing, punctuation, lexical ban list).</div>`;
    }

    const jContainer = document.getElementById("judgementViolationsList");
    if (jContainer) {
      jContainer.innerHTML =
        judgementList.length > 0
          ? judgementList.map(renderViolationCardHtml).join("")
          : `<div class="p-3 rounded-lg bg-emerald-50 border border-emerald-600/20 text-emerald-900 font-mono-code text-xs">✓ All judgement calls aligned (editorial voice, cadence, authority, and token coherence).</div>`;
    }

    const fixedPre = document.getElementById("checkFixedOutputPre");
    if (fixedPre) {
      fixedPre.textContent = data.fixed_content || data.original_content || "";
    }
  }

  function bindEvents() {
    // Section filter tabs
    document.querySelectorAll(".section-nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.getAttribute("data-section-tab");
        document.querySelectorAll(".section-nav-btn").forEach((b) => {
          b.classList.remove("bg-[#0B0C0E]", "text-white");
          b.classList.add("text-[#0B0C0E]");
        });
        btn.classList.add("bg-[#0B0C0E]", "text-white");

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
        const res = await fetch(`/api/presets/${presetId}/load`, { method: "POST" });
        if (res.ok) {
          const data = await res.json();
          renderBrand(data.brand);
          showToast(`Loaded ${data.brand.company_name} Brand Home`);
        }
      });
    }

    // URL Onboarding
    const onboardForm = document.getElementById("onboardForm");
    const onboardErrorBanner = document.getElementById("onboardErrorBanner");
    const onboardUrlInput = document.getElementById("onboardUrlInput");

    function setOnboardInlineError(msg) {
      if (!onboardErrorBanner) return;
      if (msg) {
        onboardErrorBanner.textContent = msg;
        onboardErrorBanner.classList.remove("hidden");
        if (onboardUrlInput) {
          onboardUrlInput.classList.add("border-rose-600");
        }
      } else {
        onboardErrorBanner.textContent = "";
        onboardErrorBanner.classList.add("hidden");
        if (onboardUrlInput) {
          onboardUrlInput.classList.remove("border-rose-600");
        }
      }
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
      btn.innerHTML = `<span>Synthesizing Brand System...</span>`;
      try {
        const res = await fetch("/api/onboard/url", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            url: urlInput.value,
            notes: notesInput.value || null,
            fetch_live: true,
          }),
        });
        const data = await res.json();
        if (!res.ok) {
          const errMsg = typeof data.detail === "string" ? data.detail : "Onboarding failed: invalid or restricted URL";
          setOnboardInlineError(errMsg);
          showToast(errMsg);
        } else {
          setOnboardInlineError(null);
          renderBrand(data.brand);
          const mc = data.merge_counts || {};
          showToast(
            `Staged ${mc.staged_proposed ?? 0} proposed items (kept ${mc.kept_accepted ?? 0} accepted)`
          );
        }
      } catch (err) {
        setOnboardInlineError("Network error during onboarding");
        showToast("Network error during onboarding");
      } finally {
        btn.disabled = false;
        btn.innerHTML = origText;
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
          const res = await fetch("/api/onboard/followup", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ answers }),
          });
          const data = await res.json();
          if (!res.ok) {
            showToast(data.detail || "Please answer at least one question");
          } else {
            renderBrand(data.brand);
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
        const res = await fetch(`/api/brand/${section}/${itemId}`, {
          method: "PATCH",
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

      const delBtn = e.target.closest("[data-delete-item]");
      if (delBtn) {
        const [section, itemId] = delBtn.getAttribute("data-delete-item").split(":");
        const res = await fetch(`/api/brand/${section}/${itemId}`, { method: "DELETE" });
        if (res.ok) {
          const data = await res.json();
          renderBrand(data.brand);
          showToast(`Removed item from ${section}`);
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
    document.getElementById("closeExportModalBtn").addEventListener("click", () => {
      document.getElementById("exportModal").classList.add("hidden");
    });
    document.querySelectorAll(".export-tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeExportTab = btn.getAttribute("data-export-tab");
        document.querySelectorAll(".export-tab-btn").forEach((b) => {
          b.className = "export-tab-btn px-3 py-1.5 rounded-lg text-xs font-mono-code bg-white/10 text-white/80 hover:bg-white/15";
        });
        btn.className = "export-tab-btn px-3 py-1.5 rounded-lg text-xs font-mono-code bg-[#FF4F1F] text-white";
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
          '<section style="background: linear-gradient(90deg, #FF00FF, #00FFFF); color: #123456; font-family: Comic Sans MS, cursive;">\n' +
          "  <h1>UNLEASH REVOLUTIONARY BRAND MAGIC!</h1>\n" +
          "  <p>We sort of think our intuitive platform will maybe help your team build better.</p>\n" +
          "</section>";
        if (checkFormatSelect) checkFormatSelect.value = "html";
      });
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
            showToast(
              data.passed
                ? "Artifact passed all brand checks (100/100)"
                : `Found ${data.counts?.total_violations || 0} brand violation(s)`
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
  }

  document.addEventListener("DOMContentLoaded", () => {
    bindEvents();
    fetchBrandState();
  });
})();
