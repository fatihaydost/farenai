// Small pieces shared by the page and the demo window.

export const esc = (value) =>
  String(value).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

// Stroke icons from the app (frontend/src/components/Icons.tsx), so the mock reads as the product.
const ICON_PATHS = {
  chevron: '<path d="M6 9l6 6 6-6"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7.5V12l3 2"/>',
  compass: '<circle cx="12" cy="12" r="9"/><polygon points="15.8 8.2 13.7 13.7 8.2 15.8 10.3 10.3 15.8 8.2"/>',
  refresh: '<path d="M20 12a8 8 0 1 1-2.4-5.7"/><path d="M20 4v5h-5"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="M20 20l-4.2-4.2"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 3v1.5M12 19.5V21M3 12h1.5M19.5 12H21M5.6 5.6l1.1 1.1M17.3 17.3l1.1 1.1M5.6 18.4l1.1-1.1M17.3 6.7l1.1-1.1"/>',
  panelClose: '<rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M9 4v16M16.5 9.5 14 12l2.5 2.5"/>',
  undo: '<path d="M4 12a8 8 0 1 0 2.4-5.7"/><path d="M4 4v5h5"/>',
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

export function icon(name, cls = "") {
  return `<svg class="i ${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${ICON_PATHS[name]}</svg>`;
}

// GitHub's own mark (Octicons, MIT), in currentColor.
export const GITHUB =
  '<svg class="i" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path fill="currentColor" d="M8 0c4.42 0 8 3.58 8 8a8.013 8.013 0 0 1-5.45 7.59c-.4.08-.55-.17-.55-.38 0-.27.01-1.13.01-2.2 0-.75-.25-1.23-.54-1.48 1.78-.2 3.65-.88 3.65-3.95 0-.88-.31-1.59-.82-2.15.08-.2.36-1.02-.08-2.12 0 0-.67-.22-2.2.82-.64-.18-1.32-.27-2-.27-.68 0-1.36.09-2 .27-1.53-1.03-2.2-.82-2.2-.82-.44 1.1-.16 1.92-.08 2.12-.51.56-.82 1.28-.82 2.15 0 3.06 1.86 3.75 3.64 3.95-.23.2-.44.55-.51 1.07-.46.21-1.61.55-2.33-.66-.15-.24-.6-.83-1.23-.82-.67.01-.27.38.01.53.34.19.73.9.82 1.13.16.45.68 1.31 2.69.94 0 .67.01 1.3.01 1.49 0 .21-.15.45-.55.38A7.995 7.995 0 0 1 0 8c0-4.42 3.58-8 8-8Z"/></svg>';

export const logo = (base) =>
  `<img class="logo logo-light" src="${base}assets/img/logo-light.svg" alt="FarenAI" width="138" height="24"/><img class="logo logo-dark" src="${base}assets/img/logo-dark.svg" alt="FarenAI" width="138" height="24"/>`;
export const symbol = (base, cls = "") =>
  `<img class="symbol symbol-light ${cls}" src="${base}assets/img/symbol-light.svg" alt="" width="28" height="28"/><img class="symbol symbol-dark ${cls}" src="${base}assets/img/symbol-dark.svg" alt="" width="28" height="28"/>`;

export function codeBlock(lines, cls = "") {
  return `<pre class="code ${cls}"><code>${lines.map((line) => esc(line)).join("\n")}</code></pre>`;
}

export function diffBlock(rows, cls = "") {
  return `<pre class="code diff ${cls}"><code>${rows
    .map(([sign, line]) => {
      const kind = sign === "+" ? "add" : sign === "-" ? "del" : "ctx";
      return `<span class="d-${kind}"><span class="d-sign">${sign === " " ? " " : sign}</span>${esc(line)}</span>`;
    })
    .join("")}</code></pre>`;
}

/** Rows of a change list, as in the app's Changes tab: what happened, the record, old and new value. */
export function changeRows(items, kinds) {
  return items
    .map((item) => {
      const kind = item.kind === "added" ? '<i class="m-dot"></i>' : item.kind === "changed" ? icon("arrow") : "";
      const value = item.to
        ? `${esc(item.field)} ${item.from ? `<s>${esc(item.from)}</s> → ` : ""}<mark>${esc(item.to)}</mark>`
        : "";
      return `<li class="change"><span class="m-kind">${kind}${esc(kinds[item.kind])}</span><b>${esc(item.title)}</b><p>${[item.note ? esc(item.note) : "", value].filter(Boolean).join(" ")}</p><span class="fb-pair" aria-hidden="true"><span class="fb">${icon("thumbUp")}</span><span class="fb">${icon("thumbDown")}</span></span></li>`;
    })
    .join("");
}
