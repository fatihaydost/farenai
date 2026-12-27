import { appMock } from "./appmock.mjs";
import { changeRows, codeBlock, diffBlock, esc, GITHUB, icon, logo, symbol } from "./parts.mjs";
import { readingGlyph, scope, trail } from "./radar.mjs";

const REPO = "https://github.com/fatihaydost/farenai";
export const SITE = "https://fatihaydost.github.io/farenai/";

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
          <ul class="brief-list">${changeRows(item.rows, t.cases.kinds)}</ul>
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
<link rel="preload" href="${base}assets/fonts/saira-400-700.woff2" as="font" type="font/woff2" crossorigin/>
<link rel="preload" href="${base}assets/fonts/jura-400-600.woff2" as="font" type="font/woff2" crossorigin/>
<link rel="stylesheet" href="${base}assets/css/site.css"/>
<link rel="stylesheet" href="${base}assets/css/demo.css"/>
<script>
document.documentElement.classList.add("js");
${
  t.lang === "en"
    ? `(function(){try{if(/[?&]lang=en\\b/.test(location.search)){localStorage.setItem("farenai-lang","en");return;}var s=localStorage.getItem("farenai-lang");var n=(navigator.languages&&navigator.languages[0])||navigator.language||"";if(s==="tr"||(!s&&/^tr\\b/i.test(n))){location.replace("tr/"+location.hash);}}catch(e){}})();`
    : ""
}
</script>
<script defer src="${base}assets/js/radar3d.js"></script>
<script defer src="${base}assets/js/app-radar.js"></script>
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
        <div class="term-bar"><div class="term-tabs" role="tablist" aria-label="${esc(t.install.terminal)}">${installTabs}</div><button class="copy" type="button" data-copy data-copied="${esc(t.install.copied)}">${icon("copy", "ic-copy")}${icon("done", "ic-done")}<span>${esc(t.install.copy)}</span></button></div>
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
