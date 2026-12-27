#!/usr/bin/env node
// Bundles the app's own source-page radar for the demo window, so the site shows the real drawing.
//   node site/radar.build.mjs            needs `npm install` in frontend/
//   APP_DIR=../other/frontend node site/radar.build.mjs
// The result is committed: the site build itself stays free of dependencies.
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const app = resolve(process.env.APP_DIR ?? join(here, "..", "frontend"));
const require = createRequire(join(app, "package.json"));
const rolldown = await import(pathToFileURL(createRequire(require.resolve("vite")).resolve("rolldown")).href);

// The app's radar always turns; on the site the demo's pause button has to hold it. Its frames go
// through FarenFrame, which keeps the next one back while the demo is paused.
// The window is also drawn enlarged (a CSS scale). FarenFrame.scale is its largest size: the canvas
// gets that many more pixels, and pointer positions are brought back to the unscaled drawing.
const frame = `var FarenFrame=(()=>{let held=null,paused=false;const next=(run)=>paused?(held=run,-1):requestAnimationFrame(run);next.scale=1;next.pause=(on)=>{paused=on;if(!on&&held){const run=held;held=null;requestAnimationFrame(run)}};return next})();`;

const SWAPS = [
  ["dpr = Math.min(window.devicePixelRatio || 1, 2);", "dpr = Math.min((window.devicePixelRatio || 1) * FarenFrame.scale, 2.5);"],
  ["event.clientX - origin.left;", "(event.clientX - origin.left) * (stage.clientWidth / origin.width);"],
  ["event.clientY - origin.top;", "(event.clientY - origin.top) * (stage.clientHeight / origin.height);"],
];
const forSite = {
  name: "for-site",
  transform(code, id) {
    if (!id.endsWith("radarScene.ts")) return null;
    return SWAPS.reduce((text, [from, to]) => {
      if (text.split(from).length !== 2) throw new Error(`radarScene.ts changed, look at: ${from}`);
      return text.replace(from, to);
    }, code);
  },
};

const bundle = await rolldown.rolldown({
  input: join(app, "src", "lib", "radarScene.ts"),
  plugins: [forSite],
  transform: { define: { requestAnimationFrame: "FarenFrame" } },
});
await bundle.write({
  file: join(here, "static", "js", "app-radar.js"),
  format: "iife",
  name: "FarenAppRadar",
  minify: true,
  banner: `/* Built from frontend/src/lib/radarScene.ts by site/radar.build.mjs. Do not edit. */\n${frame}`,
});
await bundle.close();
