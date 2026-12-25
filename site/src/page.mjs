import { readingGlyph, scope, trail } from "./radar.mjs";

const REPO = "https://github.com/fatihaydost/farenai";
export const SITE = "https://fatihaydost.github.io/farenai/";

const esc = (value) =>
  String(value).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

// Stroke icons from the app (frontend/src/components/Icons.tsx), so the mock reads as the product.
const ICON_PATHS = {
  bell: '<path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M10.3 21a2 2 0 0 0 3.4 0"/>',
  play: '<polygon points="7 5 19 12 7 19 7 5"/>',
  pause: '<rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/>',
  radar: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.5"/><path d="M12 12l6.4-6.4"/>',
  plus: '<path d="M12 5v14"/><path d="M5 12h14"/>',
  check: '<circle cx="12" cy="12" r="9"/><path d="M8.5 12.5l2.5 2.5 4.5-5"/>',
  shield: '<path d="M12 3 5 6v6c0 4.5 3 7.8 7 9 4-1.2 7-4.5 7-9V6l-7-3z"/><path d="M9 12.2l2 2 4-4.2"/>',
  sliders:
    '<line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="2" y1="14" x2="6" y2="14"/><line x1="10" y1="8" x2="14" y2="8"/><line x1="18" y1="16" x2="22" y2="16"/>',
  sparkles:
    '<path d="M12 3l1.8 4.9L19 9.5l-5.2 1.6L12 16l-1.8-4.9L5 9.5l5.2-1.6z"/><path d="M19 15l.7 1.8 1.8.7-1.8.7-.7 1.8-.7-1.8-1.8-.7 1.8-.7z"/>',
  terminal: '<polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/>',
  code: '<polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/>',
  alert: '<path d="M12 3.8 2.6 20h18.8z"/><path d="M12 10v4.5"/><path d="M12 17.2h.01"/>',
  octagon:
    '<polygon points="7.86 3 16.14 3 21 7.86 21 16.14 16.14 21 7.86 21 3 16.14 3 7.86 7.86 3"/><path d="M12 8v4.5"/><path d="M12 16h.01"/>',
  activity: '<polyline points="22 12 18 12 15 20 9 4 6 12 2 12"/>',
  diff: '<circle cx="6" cy="6" r="2.5"/><circle cx="18" cy="18" r="2.5"/><path d="M6 8.5V18a2 2 0 0 0 2 2h7.5"/><path d="M18 15.5V6a2 2 0 0 0-2-2H8.5"/>',
  user: '<path d="M20 21a8 8 0 0 0-16 0"/><circle cx="12" cy="8" r="4"/>',
  external:
    '<path d="M14 4h6v6"/><path d="M20 4l-9 9"/><path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
  thumbUp:
    '<path d="M7 10v11"/><path d="M14.5 9V5.2a2.2 2.2 0 0 0-2.2-2.2l-3.8 7v11h8.8a2 2 0 0 0 2-1.7l1.2-7.3a2 2 0 0 0-2-2.3h-4z"/>',
  thumbDown:
    '<path d="M17 14V3"/><path d="M9.5 15v3.8a2.2 2.2 0 0 0 2.2 2.2l3.8-7V3H6.7a2 2 0 0 0-2 1.7l-1.2 7.3a2 2 0 0 0 2 2.3h4z"/>',
  arrow: '<path d="M5 12h14"/><path d="M13 6l6 6-6 6"/>',
  copy: '<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
  done: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  menu: '<path d="M4 7h16"/><path d="M4 12h16"/><path d="M4 17h16"/>',
  close: '<line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>',
  globe:
    '<circle cx="12" cy="12" r="9"/><path d="M3 12h18"/><path d="M12 3a14 14 0 0 1 0 18"/><path d="M12 3a14 14 0 0 0 0 18"/>',
};

function icon(name, cls = "") {
  return `<svg class="i ${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${ICON_PATHS[name]}</svg>`;
}

// GitHub's own mark (Octicons, MIT), in currentColor.
const GITHUB =
  '<svg class="i" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path fill="currentColor" d="M8 0c4.42 0 8 3.58 8 8a8.013 8.013 0 0 1-5.45 7.59c-.4.08-.55-.17-.55-.38 0-.27.01-1.13.01-2.2 0-.75-.25-1.23-.54-1.48 1.78-.2 3.65-.88 3.65-3.95 0-.88-.31-1.59-.82-2.15.08-.2.36-1.02-.08-2.12 0 0-.67-.22-2.2.82-.64-.18-1.32-.27-2-.27-.68 0-1.36.09-2 .27-1.53-1.03-2.2-.82-2.2-.82-.44 1.1-.16 1.92-.08 2.12-.51.56-.82 1.28-.82 2.15 0 3.06 1.86 3.75 3.64 3.95-.23.2-.44.55-.51 1.07-.46.21-1.61.55-2.33-.66-.15-.24-.6-.83-1.23-.82-.67.01-.27.38.01.53.34.19.73.9.82 1.13.16.45.68 1.31 2.69.94 0 .67.01 1.3.01 1.49 0 .21-.15.45-.55.38A7.995 7.995 0 0 1 0 8c0-4.42 3.58-8 8-8Z"/></svg>';

const logo = (base) =>
  `<img class="logo logo-light" src="${base}assets/img/logo-light.svg" alt="FarenAI" width="138" height="24"/><img class="logo logo-dark" src="${base}assets/img/logo-dark.svg" alt="FarenAI" width="138" height="24"/>`;
const symbol = (base, cls = "") =>
  `<img class="symbol symbol-light ${cls}" src="${base}assets/img/symbol-light.svg" alt="" width="28" height="28"/><img class="symbol symbol-dark ${cls}" src="${base}assets/img/symbol-dark.svg" alt="" width="28" height="28"/>`;

const EVENT_ICON = {
  agent: "sparkles",
  tool: "terminal",
  code: "code",
  approve: "user",
  ok: "shield",
  check: "check",
  change: "activity",
  brief: "sparkles",
  warn: "alert",
  diff: "diff",
};

function codeBlock(lines, cls = "") {
  return `<pre class="code ${cls}"><code>${lines.map((line) => esc(line)).join("\n")}</code></pre>`;
}

function diffBlock(rows, cls = "") {
  return `<pre class="code diff ${cls}"><code>${rows
    .map(([sign, line]) => {
      const kind = sign === "+" ? "add" : sign === "-" ? "del" : "ctx";
      return `<span class="d-${kind}"><span class="d-sign">${sign === " " ? " " : sign}</span>${esc(line)}</span>`;
    })
    .join("")}</code></pre>`;
}

function briefRows(items) {
  const levelIcon = { high: "octagon", medium: "alert", low: "check" };
  return items
    .map(
      (item) =>
        `<li class="brief-row"><span class="lvl lvl-${item.level}">${icon(levelIcon[item.level])}${esc(item.label)}</span><span class="brief-title">${esc(item.title)}${icon("external", "ext")}</span><span class="brief-note">${esc(item.note)}</span></li>`,
    )
    .join("");
}

function event(ev) {
  const status = ev.status ? ` data-status="${ev.status}"` : "";
  if (ev.kind === "check" || ev.kind === "change") {
    return `<li class="ev ev-row ev-${ev.kind}"${status}><span class="ev-icon">${icon(EVENT_ICON[ev.kind])}</span><span class="ev-line"><strong>${esc(ev.title)}</strong><span class="ev-meta">${esc(ev.meta)}</span><span class="ev-cost">${esc(ev.cost)}</span><span class="ev-t">${esc(ev.t)}</span></span></li>`;
  }
  const head = `<div class="ev-line"><strong>${esc(ev.title)}</strong>${ev.mono ? `<span class="ev-mono">${esc(ev.mono)}</span>` : ""}${ev.meta ? `<span class="ev-meta">${esc(ev.meta)}</span>` : ""}<span class="ev-t">${esc(ev.t)}</span></div>`;
  let body = "";
  if (ev.body) body += `<p class="ev-text">${ev.body}</p>`;
  if (ev.code) body += codeBlock(ev.code, "code-sm");
  if (ev.diff) body += diffBlock(ev.diff, "code-sm");
  if (ev.brief) body += `<div class="ev-card"><p class="ev-card-title">${esc(ev.brief)}</p><ul>${briefRows(ev.items)}</ul></div>`;
  return `<li class="ev ev-${ev.kind}"${status}><span class="ev-icon">${icon(EVENT_ICON[ev.kind])}</span><div class="ev-body">${head}${body}</div></li>`;
}

function appMock(t, base) {
  const a = t.app;
  const statusLabels = esc(JSON.stringify(a.status));
  const feeds = a.phases
    .map(
      (phase, index) =>
        `<ol class="feed" id="feed-${phase.id}" role="tabpanel" aria-labelledby="phase-${phase.id}" data-phase="${phase.id}"${index === 0 ? "" : " hidden"}>${phase.events.map(event).join("")}</ol>`,
    )
    .join("");
  const sources = a.list
    .map(
      (item, index) =>
        `<li class="side-src${index === 0 ? " is-active" : ""}">${icon(index === 2 ? "shield" : "check")}<span><b>${esc(item.name)}</b><small>${esc(item.meta)}</small></span></li>`,
    )
    .join("");
  return `
  <div class="app" role="group" aria-label="${esc(a.label)}" data-demo data-status-labels="${statusLabels}">
    <aside class="app-side" aria-hidden="true">
      <div class="side-logo">${symbol(base, "side-symbol")}<span>FarenAI</span></div>
      <ul class="side-nav">
        <li>${icon("bell")}<span>${esc(a.alerts)}</span><em class="badge">1</em></li>
        <li>${icon("play")}<span>${esc(a.actions)}</span></li>
      </ul>
      <p class="side-h">${esc(a.radars)}</p>
      <ul class="side-nav"><li class="side-radar">${icon("radar")}<span><b>${esc(a.radar)}</b><small>${esc(a.radarMeta)}</small></span></li></ul>
      <p class="side-h">${esc(a.sources)}</p>
      <ul class="side-nav">${sources}</ul>
      <div class="side-foot">${icon("sliders")}<span>${esc(a.settings)}</span></div>
    </aside>
    <div class="app-main">
      <div class="app-top"><span class="crumb">${esc(a.crumb)} <i>/</i> <b>${esc(a.source)}</b></span><span class="live"><i></i>${esc(a.live)}</span></div>
      <div class="app-head">
        <div class="app-title"><b>${esc(a.source)}</b><span>${esc(a.url)}</span></div>
        <span class="pill" data-pill data-status="healthy"><i></i><span data-pill-text>${esc(a.status.healthy)}</span></span>
        <button class="icon-btn" type="button" data-demo-toggle aria-pressed="false" data-label-pause="${esc(a.pause)}" data-label-play="${esc(a.play)}" aria-label="${esc(a.pause)}">${icon("pause", "ic-pause")}${icon("play", "ic-play")}</button>
      </div>
      <div class="app-feed">${feeds}</div>
    </div>
  </div>
  <div class="phases" role="tablist" aria-label="${esc(a.label)}">
    ${a.phases
      .map(
        (phase, index) =>
          `<button class="phase" type="button" role="tab" id="phase-${phase.id}" aria-controls="feed-${phase.id}" aria-selected="${index === 0}" tabindex="${index === 0 ? 0 : -1}" data-phase-tab="${phase.id}"><span class="phase-bar"><i></i></span><span class="phase-k">${String(index + 1).padStart(2, "0")} · ${esc(phase.tab)} <em>${esc(phase.who)}</em></span><span class="phase-t">${esc(phase.text)}</span></button>`,
      )
      .join("")}
  </div>`;
}

function langSwitch(t, base) {
  const here = `<a class="lang-opt" aria-current="true" href="${base}${t.path}" hreflang="${t.lang}" lang="${t.lang}" data-lang="${t.lang}">${t.lang.toUpperCase()}</a>`;
  const there = `<a class="lang-opt" href="${base}${t.other.path}" hreflang="${t.other.lang}" lang="${t.other.lang}" data-lang="${t.other.lang}" title="${esc(t.other.label)}">${t.other.short}</a>`;
  const ordered = t.lang === "en" ? here + there : there + here;
  return `<div class="lang" role="group" aria-label="${esc(t.nav.language)}">${icon("globe")}${ordered}</div>`;
}

export function render(t) {
  // Relative paths keep the site working under /farenai/ on GitHub Pages and on any local server.
  const base = t.path ? "../" : "";
  const canonical = `${SITE}${t.path}`;
  const alt = `${SITE}${t.other.path}`;
  const enUrl = t.lang === "en" ? canonical : alt;
  const trUrl = t.lang === "tr" ? canonical : alt;

  const steps = t.how.steps
    .map((step, index) => {
      const art =
        index === 0
          ? readingGlyph()
          : index === 1
            ? scope({ rings: 3, step: 14, density: 0.7, r: [0.8, 2.2], className: "glyph" })
            : scope({ rings: 3, step: 14, density: 0.7, r: [0.8, 2.2], echoes: [{ ring: 2, deg: -78 }], className: "glyph" });
      return `<article class="step"><div class="step-top"><div class="step-art">${art}</div><span class="tag">${esc(step.tag)}</span></div><h3><span class="num">${index + 1}</span>${esc(step.title)}</h3><p>${esc(step.text)}</p></article>`;
    })
    .join("");

  const caseTabs = t.cases.items
    .map(
      (item, index) =>
        `<button class="case" type="button" role="tab" id="case-${item.id}" aria-controls="brief-${item.id}" aria-selected="${index === 0}" tabindex="${index === 0 ? 0 : -1}"><span class="case-title">${esc(item.title)}</span><span class="case-text">${esc(item.text)}</span></button>`,
    )
    .join("");
  const casePanels = t.cases.items
    .map(
      (item, index) =>
        `<div class="brief" id="brief-${item.id}" role="tabpanel" aria-labelledby="case-${item.id}"${index === 0 ? "" : " hidden"}>
          <div class="brief-head"><span class="brief-src">${icon("check")}<b>${esc(item.source)}</b><span>${esc(item.url)}</span></span><span class="ai">${icon("sparkles")}${esc(t.cases.ai)}</span></div>
          <p class="brief-k">${esc(t.cases.briefing)}</p>
          <h3 class="brief-h">${esc(item.brief)}</h3>
          <ul class="brief-list">${briefRows(item.rows)}</ul>
          <div class="brief-foot" aria-hidden="true"><span class="fb">${icon("thumbUp")}</span><span class="fb">${icon("thumbDown")}</span></div>
        </div>`,
    )
    .join("");

  const stages = t.heal.stages
    .map(
      (stage) =>
        `<li class="stage"><b>${esc(stage.k)}</b><span>${esc(stage.v)}</span></li>`,
    )
    .join("");

  const features = t.features.items
    .map((item) => `<article class="feat">${trail(Boolean(item.echo))}<h3>${esc(item.title)}</h3><p>${esc(item.text)}</p></article>`)
    .join("");

  const installTabs = t.install.tabs
    .map(
      (tab, index) =>
        `<button class="term-tab" type="button" role="tab" id="tab-${tab.id}" aria-controls="term-${tab.id}" aria-selected="${index === 0}" tabindex="${index === 0 ? 0 : -1}">${esc(tab.label)}</button>`,
    )
    .join("");
  const installPanels = t.install.tabs
    .map((tab, index) => {
      const copyText = tab.lines
        .filter(([kind]) => kind === "$")
        .map(([, line]) => line)
        .join("\n");
      const body = tab.lines
        .map(([kind, line]) => {
          if (kind === "c") return `<span class="t-c">${esc(line)}</span>`;
          if (kind === "$") return `<span class="t-cmd"><span class="t-p" aria-hidden="true">$ </span>${esc(line)}</span>`;
          return `<span class="t-blank"> </span>`;
        })
        .join("");
      return `<div class="term-panel" id="term-${tab.id}" role="tabpanel" aria-labelledby="tab-${tab.id}" data-copy-text="${esc(copyText)}"${index === 0 ? "" : " hidden"}><pre class="term-code"><code>${body}</code></pre></div>`;
    })
    .join("");

  const navLinks = `
    <a href="#how">${esc(t.nav.how)}</a>
    <a href="#cases">${esc(t.nav.cases)}</a>
    <a href="#features">${esc(t.nav.features)}</a>
    <a href="#install">${esc(t.nav.install)}</a>`;

  return `<!doctype html>
<html lang="${t.lang}">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>${esc(t.meta.title)}</title>
<meta name="description" content="${esc(t.meta.description)}"/>
<link rel="canonical" href="${canonical}"/>
<link rel="alternate" hreflang="en" href="${enUrl}"/>
<link rel="alternate" hreflang="tr" href="${trUrl}"/>
<link rel="alternate" hreflang="x-default" href="${enUrl}"/>
<meta name="theme-color" content="#f4f6f5" media="(prefers-color-scheme: light)"/>
<meta name="theme-color" content="#0b1110" media="(prefers-color-scheme: dark)"/>
<meta name="color-scheme" content="light dark"/>
<meta property="og:type" content="website"/>
<meta property="og:site_name" content="FarenAI"/>
<meta property="og:title" content="${esc(t.meta.title)}"/>
<meta property="og:description" content="${esc(t.meta.description)}"/>
<meta property="og:url" content="${canonical}"/>
<meta property="og:locale" content="${t.locale}"/>
<meta property="og:image" content="${SITE}assets/img/og-${t.lang}.png"/>
<meta property="og:image:width" content="1200"/>
<meta property="og:image:height" content="630"/>
<meta property="og:image:alt" content="${esc(t.meta.ogAlt)}"/>
<meta name="twitter:card" content="summary_large_image"/>
<link rel="icon" href="${base}assets/img/favicon.svg" type="image/svg+xml"/>
<link rel="preload" href="${base}assets/fonts/atkinson-hyperlegible-next-400.woff2" as="font" type="font/woff2" crossorigin/>
<link rel="preload" href="${base}assets/fonts/atkinson-hyperlegible-next-700.woff2" as="font" type="font/woff2" crossorigin/>
<link rel="stylesheet" href="${base}assets/css/site.css"/>
<script>
document.documentElement.classList.add("js");
${
  t.lang === "en"
    ? `(function(){try{if(/[?&]lang=en\\b/.test(location.search)){localStorage.setItem("farenai-lang","en");return;}var s=localStorage.getItem("farenai-lang");var n=(navigator.languages&&navigator.languages[0])||navigator.language||"";if(s==="tr"||(!s&&/^tr\\b/i.test(n))){location.replace("tr/"+location.hash);}}catch(e){}})();`
    : ""
}
</script>
<script defer src="${base}assets/js/radar3d.js"></script>
<script defer src="${base}assets/js/site.js"></script>
</head>
<body>
<a class="skip" href="#main">${esc(t.skip)}</a>
<header class="nav" data-nav>
  <div class="wrap nav-in">
    <a class="brand" href="${base}${t.path}" aria-label="FarenAI">${logo(base)}</a>
    <nav class="nav-links" id="nav-links" aria-label="${esc(t.nav.label)}">${navLinks}</nav>
    <div class="nav-end">
      ${langSwitch(t, base)}
      <a class="btn btn-ghost btn-sm nav-gh" href="${REPO}">${GITHUB}<span>${esc(t.nav.github)}</span></a>
      <button class="menu-btn" type="button" aria-expanded="false" aria-controls="nav-links" data-menu data-open="${esc(t.nav.menuOpen)}" data-close="${esc(t.nav.menuClose)}" aria-label="${esc(t.nav.menuOpen)}">${icon("menu", "ic-menu")}${icon("close", "ic-close")}</button>
    </div>
  </div>
</header>

<main id="main">
  <section class="hero" id="top">
    <div class="field" aria-hidden="true"><i class="g1"></i><i class="g2"></i><i class="g3"></i></div>
    <div class="hero-bg" aria-hidden="true"><div class="hero-scope"></div></div>
    <div class="wrap hero-in">
      <ul class="chips">${t.hero.chips.map((chip) => `<li>${esc(chip)}</li>`).join("")}</ul>
      <h1>${t.hero.title.map((line) => `<span>${esc(line)}</span>`).join(" ")}</h1>
      <p class="lead">${esc(t.hero.lead)}</p>
      <div class="actions">
        <a class="btn btn-primary" href="#install">${esc(t.hero.primary)}${icon("arrow")}</a>
        <a class="btn btn-ghost" href="${REPO}">${GITHUB}${esc(t.hero.secondary)}</a>
      </div>
    </div>
    <div class="wrap demo">${appMock(t, base)}</div>
  </section>

  <section class="sec" id="how" aria-labelledby="how-h">
    <div class="wrap">
      <p class="eyebrow">${esc(t.how.eyebrow)}</p>
      <h2 id="how-h">${esc(t.how.title)}</h2>
      <p class="sec-lead">${esc(t.how.lead)}</p>
      <div class="steps">${steps}</div>
    </div>
  </section>

  <section class="sec" id="cases" aria-labelledby="cases-h">
    <div class="wrap">
      <h2 id="cases-h">${esc(t.cases.title)}</h2>
      <p class="sec-lead">${esc(t.cases.lead)}</p>
      <div class="cases">
        <div class="case-list" role="tablist" aria-label="${esc(t.cases.title)}" aria-orientation="vertical">${caseTabs}</div>
        <div class="case-panels">${casePanels}</div>
      </div>
    </div>
  </section>

  <section class="sec band" id="heal" aria-labelledby="heal-h">
    <div class="field field-heal" aria-hidden="true"><i class="g1"></i><i class="g2"></i></div>
    <div class="wrap">
      <p class="eyebrow">${esc(t.heal.eyebrow)}</p>
      <h2 id="heal-h">${esc(t.heal.title)}</h2>
      <p class="sec-lead">${esc(t.heal.lead)}</p>
      <div class="heal">
        <div class="pane">
          <div class="pane-h"><span>${esc(t.heal.page)}</span><span class="pane-tag pane-old">${esc(t.heal.before)}</span></div>
          ${codeBlock(t.heal.pageBefore, "code-old")}
          <div class="pane-h pane-h2"><span>${esc(t.heal.page)}</span><span class="pane-tag pane-new">${esc(t.heal.after)}</span></div>
          ${codeBlock(t.heal.pageAfter)}
        </div>
        <div class="pane">
          <div class="pane-h"><span>${esc(t.heal.extractor)}</span><span class="pane-tag">v1 → v2</span></div>
          ${diffBlock(t.heal.diff)}
        </div>
      </div>
      <ol class="stages">${stages}</ol>
      <p class="heal-note">${esc(t.heal.note)}</p>
    </div>
  </section>

  <section class="sec" id="features" aria-labelledby="features-h">
    <div class="wrap">
      <h2 id="features-h">${esc(t.features.title)}</h2>
      <div class="feats">${features}</div>
    </div>
  </section>

  <section class="sec" id="install" aria-labelledby="install-h">
    <div class="wrap install">
      <div class="install-copy">
        <h2 id="install-h">${esc(t.install.title)}</h2>
        <p class="sec-lead">${esc(t.install.lead)}</p>
        <p class="install-note">${esc(t.install.js)} <code>${esc(t.install.jsCmd)}</code></p>
        <a class="link" href="${REPO}#getting-started">${esc(t.install.guide)}${icon("arrow")}</a>
      </div>
      <div class="term">
        <div class="term-bar"><span class="dots" aria-hidden="true"><i></i><i></i><i></i></span><div class="term-tabs" role="tablist" aria-label="${esc(t.install.terminal)}">${installTabs}</div><button class="copy" type="button" data-copy data-copied="${esc(t.install.copied)}">${icon("copy", "ic-copy")}${icon("done", "ic-done")}<span>${esc(t.install.copy)}</span></button></div>
        ${installPanels}
      </div>
    </div>
  </section>

  <section class="sec close" id="start" aria-labelledby="close-h">
    <div class="field field-close" aria-hidden="true"><i class="g1"></i></div>
    <div class="wrap close-in">
      ${symbol(base, "close-symbol")}
      <h2 id="close-h">${esc(t.close.title)}</h2>
      <p class="sec-lead">${esc(t.close.text)}</p>
      <div class="actions">
        <a class="btn btn-primary" href="#install">${esc(t.close.primary)}${icon("arrow")}</a>
        <a class="btn btn-ghost" href="${REPO}">${GITHUB}${esc(t.close.secondary)}</a>
      </div>
    </div>
  </section>
</main>

<footer class="foot">
  <div class="wrap foot-in">
    <div class="foot-brand">
      <a class="brand" href="${base}${t.path}" aria-label="FarenAI">${logo(base)}</a>
      <p>${esc(t.footer.tagline)}</p>
    </div>
    <nav class="foot-col" aria-label="${esc(t.footer.product)}">
      <p>${esc(t.footer.product)}</p>
      ${navLinks}
    </nav>
    <nav class="foot-col" aria-label="${esc(t.footer.project)}">
      <p>${esc(t.footer.project)}</p>
      <a href="${REPO}">GitHub</a>
      <a href="${REPO}${t.lang === "tr" ? "/blob/main/README.tr.md" : "#readme"}">${esc(t.footer.links.readme)}</a>
      <a href="${REPO}/issues">${esc(t.footer.links.issues)}</a>
      <a href="${REPO}/blob/main/LICENSE">${esc(t.footer.links.license)}</a>
    </nav>
  </div>
  <div class="wrap foot-base">
    <span>© 2026 <a href="https://github.com/fatihaydost">Fatih Aydost</a> · ${esc(t.footer.rights)}</span>
    ${langSwitch(t, base)}
  </div>
</footer>
</body>
</html>
`;
}
