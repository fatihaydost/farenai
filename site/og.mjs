#!/usr/bin/env node
// Renders the share images (static/img/og-en.png, og-tr.png) with headless Chrome.
//   node site/og.mjs            (CHROME_PATH overrides the browser)
import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import en from "./src/i18n/en.mjs";
import tr from "./src/i18n/tr.mjs";
import { scope } from "./src/radar.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const statics = join(here, "static");
function findChrome() {
  for (const name of ["google-chrome-stable", "google-chrome", "chromium", "chromium-browser"]) {
    try {
      return execFileSync("which", [name], { stdio: ["ignore", "pipe", "ignore"] }).toString().trim();
    } catch {
      /* try the next name */
    }
  }
  return "";
}
const chrome = process.env.CHROME_PATH || findChrome();
if (!chrome) throw new Error("No Chrome found; set CHROME_PATH");

const font = (weight) => pathToFileURL(join(statics, "fonts", `atkinson-hyperlegible-next-${weight}.woff2`)).href;
const headline = pathToFileURL(join(statics, "fonts", "jura-400-600.woff2")).href;
const logo = pathToFileURL(join(statics, "img", "logo-dark.svg")).href;
const art = scope({ rings: 6, step: 40, density: 0.5, r: [1.1, 4.4], o: [0.2, 0.8], echoes: [{ ring: 4, deg: -70 }, { ring: 2, deg: -110 }] });

const page = (t) => `<!doctype html><html lang="${t.lang}"><head><meta charset="utf-8"><style>
@font-face{font-family:A;src:url(${font(400)})format("woff2");font-weight:400}
@font-face{font-family:J;src:url(${headline})format("woff2");font-weight:400 600}
html,body{margin:0;width:1200px;height:630px;overflow:hidden}
body{background:#1d4b43;color:#f1f4f3;font-family:A,sans-serif;position:relative}
.art{position:absolute;right:-120px;top:50%;width:640px;height:640px;translate:0 -50%;color:#9cd4c8}
.art svg{width:100%;height:100%}.art circle{fill:currentColor}.art line{stroke:currentColor;stroke-width:1.4;opacity:.7}
.art .scope-echo-halo{fill:#f8606f;opacity:.25}.art .scope-echo-core{fill:#f8606f}
.in{position:absolute;left:80px;top:72px;bottom:64px;width:600px;display:flex;flex-direction:column}
img{height:44px;width:auto;align-self:flex-start}
h1{margin:auto 0 0;font-size:${t.lang === "tr" ? 56 : 66}px;line-height:1.04;letter-spacing:-.055em;font-family:J,A,sans-serif;font-weight:500}
h1 span{display:block}h1 span+span{color:#9cd4c8}
p{margin:26px 0 0;font-size:26px;line-height:1.4;color:#c3d6d1;max-width:560px}
.url{margin-top:34px;font:500 20px/1 ui-monospace,monospace;color:#9cd4c8}
</style></head><body><div class="art">${art}</div><div class="in"><img src="${logo}" alt=""><h1>${t.hero.title.map((l) => `<span>${l}</span>`).join("")}</h1><p>${t.og}</p><div class="url">fatihaydost.github.io/farenai</div></div></body></html>`;

const work = mkdtempSync(join(tmpdir(), "farenai-og-"));
try {
  for (const t of [
    { ...en, og: "An AI agent learns the page once. Checks run on your machine for $0 and repair themselves." },
    { ...tr, og: "Ajan sayfayı bir kez öğrenir. Sonraki kontroller bilgisayarınızda ücretsiz çalışır, bozulunca kendiliğinden onarılır." },
  ]) {
    const html = join(work, `${t.lang}.html`);
    const out = join(statics, "img", `og-${t.lang}.png`);
    writeFileSync(html, page(t));
    execFileSync(chrome, [
      "--headless=new",
      "--disable-gpu",
      "--hide-scrollbars",
      `--user-data-dir=${join(work, "profile")}`,
      "--window-size=1200,630",
      "--virtual-time-budget=2000",
      `--screenshot=${out}`,
      pathToFileURL(html).href,
    ], { stdio: "ignore" });
    if (!existsSync(out)) throw new Error(`no screenshot for ${t.lang}`);
    console.log(`wrote ${out}`);
  }
} finally {
  rmSync(work, { recursive: true, force: true });
}
