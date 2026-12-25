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
| `src/radar.mjs` | The halftone radar drawings, in the same language as the app's `RadarScope`. |
| `static/js/radar3d.js` | The 3D radar behind the hero (WebGL2). It follows the demo's phases through `farenai:step` events; `site.js` draws a flat one where WebGL2 is missing. |
| `static/` | CSS, the script, fonts and images, served under `assets/`. |

The English page sends a browser whose first language is Turkish to `/tr/` once; the language
switch remembers the choice, and `?lang=en` forces English. Colours and fonts follow the app's
Offset palette and Atkinson Hyperlegible Next, light or dark with the system setting. Headlines are
set in Jura (SIL Open Font License, `static/fonts/jura-OFL.txt`).

Pushing a change under `site/` to `main` builds and deploys the site with
`.github/workflows/pages.yml`. Pull requests only build it.
