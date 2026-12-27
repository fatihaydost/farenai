# FarenAI website

The product site at <https://fatihaydost.github.io/farenai/>, in English (`/`) and Turkish (`/tr/`).
It is plain HTML, CSS and JavaScript with no dependencies; a small Node script renders one template
into both languages.

```bash
node site/build.mjs           # build into site/dist
node site/build.mjs --serve   # build and serve on http://127.0.0.1:4173/farenai/
node site/og.mjs              # re-render the share images (needs Chrome; CHROME_PATH overrides)
```

| Path | What it holds |
|---|---|
| `src/i18n/en.mjs`, `src/i18n/tr.mjs` | Every word on the page, including the demo in the hero. Keep both files in step. |
| `src/page.mjs` | The page template. |
| `src/appmock.mjs`, `static/css/demo.css` | The demo window: the app's own screens as static markup, with the app's tokens and font. `static/js/site.js` walks through its frames. A click on a source, a record, the radar, a tab or the check stops the story and answers like the app; the rest is only drawn. On wide screens the window grows to 80% of the screen while the page scrolls past it. When the app's interface changes, change these. |
| `static/js/app-radar.js` | The app's own radar, bundled from `frontend/src/lib/radarScene.ts`. Rebuild it with `node site/radar.build.mjs` after a change there. |
| `src/radar.mjs` | The halftone radar drawings, in the same language as the app's `RadarScope`. |
| `static/js/radar3d.js` | The 3D radar behind the hero (WebGL2). It follows the demo's phases through `farenai:step` events; `site.js` draws a flat one where WebGL2 is missing. |
| `static/` | CSS, the script, fonts and images, served under `assets/`. |

The English page sends a browser whose first language is Turkish to `/tr/` once; the language
switch remembers the choice, and `?lang=en` forces English. Colours follow the app's
Offset palette, light or dark with the system setting. Text is set in Saira and headlines in Jura; the
demo window uses the app's Google Sans Flex. All are self-hosted under the SIL Open Font License
(`static/fonts/*-OFL.txt`).

Pushing a change under `site/` to `main` builds and deploys the site with
`.github/workflows/pages.yml`. Pull requests only build it.
