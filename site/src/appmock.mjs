// The demo window: FarenAI's own screens (frontend/src/components), rebuilt as static markup.
//
// Every screen is in the page at once. `data-f` names the frames a piece belongs to and
// `data-side` what the right pane shows; site.js plays the story and hides the rest. Without the
// script the frame CALM stays. Only what tells the story is a button: the sources, the records, the
// radar, Changes, X-Ray and the check. Everything else is there to look like the app.
//   l0..l5  Learn: add a page, the agent inspects it, approve the preview, the source page opens
//   w0..w4  Watch: three quiet checks, one with changes, the Changes tab; wc is a check under way
//   h0..h4  Heal: a check finds nothing, repair, X-Ray timeline, version diff, healthy again; hc as wc
//   s1..    The other sources in the menu
import { diffBlock, esc, icon, logo, symbol } from "./parts.mjs";

const CALM = "w3";
const MAIN = "l5 wc w0 w1 w2 w3 w4 h0 h1 h2 h3 h4 hc";
const BEFORE = "l5 wc w0 w1 w2";
const CHANGED = "w3 w4 h0";
const REPAIRED = "h2 h3 h4 hc";
const NEWS = "w3 w4 h0 h1 h2 h3 h4 hc s1 s2 s3 s4";

const hiddenUnless = (on) => (on ? "" : " hidden");
const at = (frames, html, cls = "", tag = "div", attrs = "") =>
  `<${tag}${cls ? ` class="${cls}"` : ""}${attrs ? ` ${attrs}` : ""} data-f="${frames}"${hiddenUnless(frames.split(" ").includes(CALM))}>${html}</${tag}>`;
const button = (cls, act, html, attrs = "") =>
  `<button type="button" class="${cls}" data-act="${act}"${attrs ? ` ${attrs}` : ""}>${html}</button>`;

/* ---------- Sources ---------- */

// Order on the disc. With this one every label finds room at the window's size; a new record takes
// the place of the one that left, so nothing else moves between two frames.
const PLACES = ["grf", "dsa", "usb", "qnf", "cbs", "cer", "ams"];

/** The records of the main source at one point of the story, in the shape every source uses. */
function mainRecords(a, state) {
  const { date, amount } = a.fields;
  return a.records
    .filter((r) => (state === "before" ? !r.added : state === "changed" || !r.gone))
    .map((r) => {
      const before = state === "before";
      const changed = state === "changed";
      const moved = changed && Boolean(r.oldDate || r.oldAmount);
      return {
        key: r.key,
        title: r.title,
        kind: !changed ? null : r.gone ? "removed" : r.added ? "added" : moved ? "changed" : null,
        reason: r.reason,
        value: (before && r.oldAmount) || r.amount,
        fields: [
          { label: date, from: moved ? r.oldDate : undefined, value: (before && r.oldDate) || r.date },
          { label: amount, from: moved ? r.oldAmount : undefined, value: (before && r.oldAmount) || r.amount },
        ],
      };
    });
}
/** A source of the menu: its changes are the rows of the use case it belongs to. */
function otherSource(t, other) {
  const item = t.cases.items.find((entry) => entry.id === other.id);
  const news = other.quiet || !item ? [] : item.rows;
  const old = other.quiet && item ? item.rows.filter((row) => row.kind !== "removed") : [];
  const plain = (title, label, value) => ({ title, kind: null, value: value ?? "", fields: value ? [{ label, value }] : [] });
  const records = [
    ...news.map((row) => ({
      title: row.title,
      kind: row.kind,
      reason: row.note ?? "",
      value: row.to ?? "",
      fields: row.to ? [{ label: row.field, from: row.from, value: row.to }] : [],
    })),
    ...old.map((row) => plain(row.title, row.field, row.to)),
    ...other.more.map(([title, label, value]) => plain(title, label, value)),
  ].map((record, index) => ({ ...record, key: `${other.key}-${index}` }));
  return {
    key: other.key,
    source: other.source ?? item.source,
    url: other.url ?? item.url,
    headline: news.length > 0 ? item.brief : null,
    time: other.time,
    records,
  };
}

const isNews = (r) => r.kind === "added" || r.kind === "changed";
const swapped = ({ from, value }) => (from ? `<s>${esc(from)}</s> → <mark>${esc(value)}</mark>` : esc(value));

function counts(a, records) {
  const found = [
    ["added", records.filter((r) => r.kind === "added").length],
    ["changed", records.filter((r) => r.kind === "changed").length],
    ["removed", records.filter((r) => r.kind === "removed").length],
  ].filter(([, n]) => n > 0);
  const live = records.filter((r) => r.kind !== "removed").length;
  const watching = a.states.watching.replace("#", `<b>${live}</b>`);
  if (found.length === 0) return `${watching} ${a.states.quiet}`;
  const parts = found.map(([kind, n]) => `<b>${n}</b> ${a.states.counted[kind]}`);
  const joined = parts.length > 1 ? `${parts.slice(0, -1).join(", ")} ${a.states.and} ${parts.at(-1)}` : parts[0];
  return `${watching} ${a.states.found.replace("#", joined)}`;
}

/* ---------- Menu ---------- */

function sidebar(a, others, base) {
  const nav = (name, label, extra = "") => `<span class="m-nav">${icon(name)}${esc(label)}${extra}</span>`;
  const own = (frames, cls, sub, mark = "") =>
    at(frames, `${mark}<span>${esc(a.source)}${sub ? `<small>${esc(sub)}</small>` : ""}</span>`, `m-nav m-member ${cls}`, "button", 'type="button" data-act="go" data-go="main"');
  const rest = "s1 s2 s3 s4";
  const groups = a.groups
    .map((name, index) => {
      const members = others.filter((other) => other.group === index);
      const count =
        index === 0
          ? at("l0", String(members.length), "", "em") + at(`l1 l2 l3 l4 ${MAIN} ${rest}`, String(members.length + 1), "", "em")
          : `<em>${members.length}</em>`;
      const mine =
        index > 0
          ? ""
          : own("l1 l2", "", a.explore.inspectingShort) +
            own("l3 l4", "is-echo", a.explore.awaiting, '<i class="m-dot"></i>') +
            own(`l5 wc w0 w1 w2 w3 w4 h0 h4 hc ${rest}`, "", "") +
            own("h1", "is-warn", a.repair.navRepairing, icon("alert")) +
            own("h2 h3", "is-warn", a.repair.navMonitoring, icon("alert"));
      return `<span class="m-group">${icon("chevron")}${esc(name)}${count}</span>${mine}${members
        .map((other) => button("m-nav m-member", "go", `<span>${esc(other.data.source)}</span>`, `data-go="${other.key}"`))
        .join("")}`;
    })
    .join("");
  return `<div class="m-side">
    <div class="m-brand">${logo(base)}<span>${icon("search")}${icon("panelClose")}</span></div>
    ${at("l0", `${icon("plus")}${esc(a.add)}`, "m-nav is-on", "span")}${at(`l1 l2 l3 l4 ${MAIN} s1 s2 s3 s4`, `${icon("plus")}${esc(a.add)}`, "m-nav", "span")}
    ${nav("sun", a.today)}
    ${nav("bell", a.alerts, at(NEWS, "1", "m-badge", "em"))}
    ${nav("play", a.approvals)}
    <span class="m-side-h">${esc(a.groupsLabel)}<span>${icon("plus")}${esc(a.addShort)}</span></span>
    ${groups}
    <span class="m-foot">${icon("sliders")}${esc(a.settings)}</span>
  </div>`;
}

/* ---------- Adding a source ---------- */

/** Adding a page: the form, the inspection, the preview that waits for approval. */
function learnPage(a) {
  const x = a.explore;
  const field = (label, value, tall = false) =>
    `<span class="m-label">${esc(label)}</span><span class="m-input${tall ? " is-tall" : ""}">${esc(value)}</span>`;
  const form = `<b class="m-h1">${esc(x.formTitle)}</b><p class="m-muted">${esc(x.formLead)}</p>
    ${field(x.address, a.address)}${field(x.name, a.source)}${field(x.goalLabel, x.goal, true)}
    <span class="m-label m-examples">${icon("sparkles")}${esc(x.examples)}</span><span class="m-chips">${x.templates.map((name) => `<span>${esc(name)}</span>`).join("")}</span>
    <div class="m-actions"><span class="m-btn is-primary">${icon("compass")}${esc(x.inspect)}</span><span class="m-btn">${esc(x.cancel)}</span></div>`;
  const progress = (meta) =>
    `<div class="m-card m-inspect"><b>${icon("compass")}${esc(x.inspecting)}${icon("refresh", "m-spin")}</b><strong>${esc(meta)}</strong><p class="m-muted">${esc(x.inspectingText)}</p></div>`;
  const rows = mainRecords(a, "before")
    .map((r) => `<tr><td>${esc(r.title)}</td>${r.fields.map((f) => `<td>${esc(f.value)}</td>`).join("")}</tr>`)
    .join("");
  const preview = `<div class="m-note">${icon("shield")}<p><b>${esc(x.previewLead)}</b> ${esc(x.previewText)}</p></div>
    <div class="m-row-head"><b>${esc(x.samples)}</b><span class="m-muted">${esc(x.samplesMeta)}</span></div>
    <table class="m-table"><thead><tr><th>${esc(a.fields.title)}</th><th>${esc(a.fields.date)}</th><th>${esc(a.fields.amount)}</th></tr></thead><tbody>${rows}</tbody></table>
    <span class="m-label m-every">${esc(x.every)}</span><span class="m-input m-select">${esc(x.hourly)}${icon("chevron")}</span>
    <div class="m-actions"><span class="m-btn is-primary m-approve">${icon("check")}${esc(x.approve)}</span><span class="m-btn">${esc(x.retry)}</span></div>`;
  return at(
    "l0 l1 l2 l3 l4",
    at("l0", form, "m-form") +
      at(
        "l1 l2 l3 l4",
        `<div class="m-title"><b class="m-h1">${esc(a.source)}</b><p><u>${esc(a.url)}</u>${at("l1 l2", esc(x.inspectingShort), "is-info", "span")}${at("l3 l4", `<i class="m-dot"></i>${esc(x.awaiting)}`, "is-echo", "span")}</p></div>` +
          at("l1", progress(x.turn1)) +
          at("l2", progress(x.turn2)) +
          at("l3 l4", preview),
      ),
    "m-page",
  );
}

/* ---------- The two panes of a source ---------- */

function recordRow(a, r) {
  const kind = r.kind === null ? "" : `<span class="m-kind">${r.kind === "added" ? '<i class="m-dot"></i>' : icon("arrow")}${esc(a.kinds[r.kind])}</span>`;
  const fields = r.fields.map((f) => `<span>${esc(f.label)} ${swapped(f)}</span>`).join("");
  return `<li data-map-key="${r.key}">${button("", "record", `<b>${esc(r.title)}</b>${kind}${r.kind && r.reason ? `<span class="m-muted">${esc(r.reason)}</span>` : ""}${fields ? `<small>${fields}</small>` : ""}`)}</li>`;
}

/** The records, under the search field and the filters. `goneBefore`: how many left in an earlier check. */
function recordList(a, frames, records, goneBefore = 0, changedAt = "") {
  const news = records.filter(isNews);
  const quiet = records.filter((r) => r.kind === null);
  const gone = records.filter((r) => r.kind === "removed").length + goneBefore;
  const tab = (label, n, on = false) => (n > 0 ? `<span${on ? ' class="is-on"' : ""}>${esc(label)} <em>${n}</em></span>` : "");
  return at(
    frames,
    `<div class="m-tools"><span class="m-search">${icon("search")}${esc(a.search)}</span><span class="m-seg">${tab(a.all, news.length + quiet.length, true)}${tab(a.changedTab, news.length)}${tab(a.removedTab, gone)}</span></div>
    ${news.length > 0 ? `<span class="m-list-h">${esc(a.changedNow)}</span>` : ""}${changedAt ? `<p class="m-last">${icon("clock")}<u>${esc(a.lastChange)} ${esc(changedAt)}</u></p>` : ""}<ul class="m-records">${[...news, ...quiet].map((r) => recordRow(a, r)).join("")}</ul>`,
  );
}

const signal = (html) => `<p class="m-signal">${html}</p>`;
const meta = (a, frames, url, time, extra = "") =>
  at(frames, `<u>${esc(url)}</u><span>${esc(a.lastCheck)} ${esc(time)}</span>${extra}`, "m-meta");
const check = (a, frames) => at(frames, `${icon("refresh")}<span>${esc(a.checkNow)}</span>`, "m-btn", "button", `type="button" data-act="check" title="${esc(a.checkNow)}"`);
const checking = (a, frames) => at(frames, `${icon("refresh", "m-spin")}<span>${esc(a.checking)}</span>`, "m-btn is-off", "span");

function mainList(a) {
  const warn = (label, name = "alert") => `<span class="is-warn">${icon(name)}${esc(label)}</span>`;
  const gone = mainRecords(a, "changed").filter((r) => r.kind === "removed").length;
  return at(
    MAIN,
    `<div class="m-head"><b>${esc(a.source)}</b>${check(a, "l5 w0 w1 w2 w3 w4 h2 h3 h4")}${at("h1", `${icon("refresh")}<span>${esc(a.checkNow)}</span>`, "m-btn is-off", "span")}${checking(a, "wc h0 hc")}</div>
    <div class="m-scroll">
      ${meta(a, "l5", a.url, a.times.learn)}${meta(a, "w0", a.url, "09:00")}${meta(a, "w1", a.url, "10:00")}${meta(a, "w2 wc", a.url, "11:00")}${meta(a, CHANGED, a.url, "12:00")}${meta(a, "h1", a.url, "13:00", warn(a.repair.repairing))}${meta(a, "h2 h3", a.url, "13:00", warn(a.repair.monitoring) + warn(a.repair.stale, "clock"))}${meta(a, "h4 hc", a.url, "15:00")}
      ${at("l5", `<p class="m-quiet">${esc(a.states.verifying)}${icon("chevron")}</p>`)}
      ${at("wc w0 w1 w2 h4 hc", signal(counts(a, mainRecords(a, "after"))))}
      ${at(CHANGED, `<p class="m-lead">${esc(a.brief.headline)}</p>${signal(counts(a, mainRecords(a, "changed")))}`)}
      ${at("h1", `<div class="m-warn">${icon("alert")}<p>${a.states.repairing}</p></div>`)}
      ${at("h2 h3", signal(a.states.repaired))}
      ${recordList(a, BEFORE, mainRecords(a, "before"))}${recordList(a, CHANGED, mainRecords(a, "changed"))}${recordList(a, "h1 h2 h3 h4 hc", mainRecords(a, "after"), gone, "12:00")}
    </div>`,
    "m-list",
  );
}

const otherList = (a, s) =>
  at(
    s.key,
    `<div class="m-head"><b>${esc(s.source)}</b>${button("m-btn", "check", `${icon("refresh")}<span>${esc(a.checkNow)}</span>`, `title="${esc(a.checkNow)}"`)}</div>
    <div class="m-scroll">${meta(a, s.key, s.url, s.time)}${s.headline ? `<p class="m-lead">${esc(s.headline)}</p>` : ""}${signal(counts(a, s.records))}${recordList(a, s.key, s.records)}</div>`,
    "m-list",
  );

function changesBody(a, frames, s) {
  const news = s.records.filter(isNews);
  if (news.length === 0) return at(frames, `<b>${esc(a.brief.none)}</b> ${esc(a.brief.noneText)}`, "m-empty", "p");
  const rows = news
    .map(
      (r) =>
        `<li><span class="m-kind">${r.kind === "added" ? '<i class="m-dot"></i>' : icon("arrow")}${esc(a.kinds[r.kind])}</span><span class="m-fb">${icon("thumbUp")}${icon("thumbDown")}</span><b>${esc(r.title)}</b><p class="m-muted">${esc(r.reason ?? "")}</p><small>${r.fields
          .filter((f) => r.kind !== "changed" || f.from)
          .map((f) => `<span>${esc(f.label)} ${swapped(f)}</span>`)
          .join("")}</small></li>`,
    )
    .join("");
  return at(
    frames,
    `<p class="m-day"><b>${esc(a.brief.day)} ${esc(s.time)}</b> ${news.length} ${esc(a.brief.count)}</p><b class="m-h2">${esc(s.headline)}</b><ul class="m-changes">${rows}</ul>`,
  );
}

function sidePane(a, main, others) {
  const x = a.xray;
  const all = [...MAIN.split(" "), ...others.map((s) => s.key)].join(" ");
  const quietMain = { records: [] };
  const mainNews = { ...main, records: mainRecords(a, "changed") };
  const tab = (side, name, label, count = "") =>
    button(`m-tab${side === "radar" ? " is-on" : ""}`, "side", `${icon(name)}<span>${esc(label)}</span>${count}`, `data-to="${side}"`);
  const number = (s) => s.records.filter(isNews).length;
  const count =
    at("w3 w4 h0 h1 h2 h3 h4 hc", String(number(mainNews)), "", "em") +
    others.filter((s) => number(s) > 0).map((s) => at(s.key, String(number(s)), "", "em")).join("");
  const subTabs = (on) =>
    `<div class="m-subtabs">${[["timeline", x.tabs[0]], ["versions", x.tabs[1]]].map(([side, name]) => button(side === on ? "is-on" : "", "side", esc(name), `data-to="${side}"`)).join("")}<span>${esc(x.tabs[2])}</span></div>`;
  const events = (rows) =>
    `<ol class="m-events">${rows.map((e) => `<li${e.warn ? ' class="is-warn"' : ""}>${icon(e.warn ? "alert" : "clock")}<span><b>${esc(e.title)}</b><small>${esc(e.meta)}</small></span><time>${esc(e.t)}</time></li>`).join("")}</ol>`;
  const calm = (time, n) => [{ title: x.finished, meta: x.ok.replace("#", n), t: time }];
  const version = (v, chips, t, note, on, back = false) =>
    `<div class="m-version${on ? " is-on" : ""}"><p><b>${v}</b>${chips.map((chip, i) => `<span${on && i === 0 ? ' class="is-on"' : ""}>${esc(chip)}</span>`).join("")}<time>${esc(t)}</time></p><small>${esc(note)}</small><span class="m-btn">${icon("code")}${esc(x.load)}</span>${back ? `<span class="m-btn">${icon("undo")}${esc(x.rollback)}</span>` : ""}</div>`;
  const history = (n, rows) => `<div class="m-card"><div class="m-row-head"><b>${esc(x.history)}</b><span class="m-muted">${n} ${esc(x.versions)}</span></div>${rows}</div>`;
  const panel = (side, html, cls = "m-body") => `<div class="${cls}" data-side="${side}"${hiddenUnless(side === "radar")}>${html}</div>`;
  return at(
    all,
    `<div class="m-head">${tab("radar", "radar", a.tabs.radar)}${tab("changes", "clock", a.tabs.changes, count)}${tab("timeline", "activity", "X-Ray")}<span class="m-tab">${icon("sliders")}<span>${esc(a.tabs.control)}</span></span><span class="m-end">${icon("panelClose")}</span></div>
    ${panel("radar", '<div class="m-scene"></div>', "m-stage")}
    ${panel("changes", changesBody(a, BEFORE, quietMain) + changesBody(a, "w3 w4 h0 h1 h2 h3 h4 hc", mainNews) + others.map((s) => changesBody(a, s.key, s)).join(""))}
    ${panel(
      "timeline",
      `${subTabs("timeline")}<div class="m-card"><div class="m-row-head"><b>${esc(x.timeline)}</b><span class="m-muted">${esc(x.steps)}</span></div>${at(BEFORE, events(calm("11:00", 6)))}${at(CHANGED, events(calm("12:00", 6)))}${at(`h1 ${REPAIRED}`, events(x.events))}${others.map((s) => at(s.key, events(calm(s.time, s.records.filter((r) => r.kind !== "removed").length)))).join("")}</div>`,
      "m-body m-xray",
    )}
    ${panel(
      "versions",
      `${subTabs("versions")}${at(`${BEFORE} ${CHANGED} h1`, history(1, version("v1", [x.active, x.explore, "HTTP"], a.times.learn, x.v1, true)))}${at(REPAIRED, `${history(2, version("v2", [x.active, x.auto, "HTTP"], "13:01", x.v2, true) + version("v1", [x.explore, "HTTP"], a.times.learn, x.v1, false, true))}<div class="m-card"><div class="m-row-head"><b>${esc(x.diff)}</b><span class="m-muted">v1 → v2</span></div>${diffBlock(x.diffRows, "code-sm")}</div>`)}${at(others.map((s) => s.key).join(" "), history(1, version("v1", [x.active, x.explore, "HTTP"], a.times.learn, x.v1Other, true)))}`,
      "m-body m-xray",
    )}`,
    "m-pane",
  );
}

/* ---------- Radar ---------- */

/** What the app's radar needs to know about the records (RadarMark in frontend/src/lib/radarMarks.ts). */
function marks(a, others) {
  const short = (value) => (value && value.length <= 14 ? value : null);
  const toMarks = (records) =>
    records
      .filter((r) => r.kind !== "removed")
      .map((r) => {
        const moved = r.kind === "changed" ? r.fields.find((f) => f.from) : undefined;
        return {
          key: r.key,
          title: r.title,
          url: null,
          value: r.value,
          before: moved && short(moved.value) ? short(moved.from) : null,
          after: moved && short(moved.from) ? short(moved.value) : null,
          kind: r.kind === "added" ? "new" : r.kind,
          weight: r.kind === "added" ? 0.9 : r.kind ? 0.6 : 0,
          reason: null,
        };
      });
  const placed = (state) => {
    const records = mainRecords(a, state);
    return toMarks(PLACES.flatMap((key) => records.filter((r) => r.key === key)));
  };
  return {
    before: placed("before"),
    changed: placed("changed"),
    after: placed("after"),
    ...Object.fromEntries(others.map((s) => [s.key, toMarks(s.records)])),
    text: a.kinds,
  };
}

/* ---------- The window ---------- */

/** The four places at the bottom of the phone (PhoneNav.tsx). */
const phoneTabs = (a) =>
  `<div class="m-phone-tabs">${[["sun", a.today], ["radar", a.sources, true], ["bell", a.alerts], ["play", a.approvals]]
    .map(([name, label, on]) => `<span${on ? ' class="is-on"' : ""}><i>${icon(name)}${name === "bell" ? at(NEWS, "1", "m-badge", "em") : ""}</i>${esc(label)}</span>`)
    .join("")}</div>`;

export function appMock(t, base) {
  const a = t.app;
  const others = a.others.map((other) => ({ ...other, data: otherSource(t, other) }));
  const sources = others.map((other) => other.data);
  const main = { headline: a.brief.headline, time: "12:00" };
  return `
  <div class="demo-track" data-track><div class="demo-pin">
  <div class="app" role="group" aria-label="${esc(a.label)}" data-demo data-frame="${CALM}" data-pane="radar" data-marks="${esc(JSON.stringify(marks(a, sources)))}">
    <div class="m-top">${symbol(base)}<label><select data-act="pick" aria-label="${esc(a.pick)}"><option value="main">${esc(a.source)}</option>${sources.map((s) => `<option value="${s.key}">${esc(s.source)}</option>`).join("")}</select>${icon("chevron")}</label><span class="m-round">${icon("search")}</span></div>
    ${sidebar(a, others, base)}
    ${learnPage(a)}
    ${mainList(a)}${sources.map((s) => otherList(a, s)).join("")}
    ${sidePane(a, main, sources)}
    ${phoneTabs(a)}
  </div>
  <div class="demo-bar">
    <div class="phases" role="tablist" aria-label="${esc(a.phasesLabel)}">
      ${a.phases
        .map(
          (phase, index) =>
            `<button class="phase" type="button" role="tab" id="phase-${phase.id}" aria-selected="${index === 1}" tabindex="${index === 1 ? 0 : -1}"><span class="phase-bar"><i></i></span><span class="phase-k">${index + 1} · ${esc(phase.tab)} <em>${esc(phase.who)}</em></span><span class="phase-t">${esc(phase.text)}</span></button>`,
        )
        .join("")}
    </div>
    <button class="icon-btn" type="button" data-demo-toggle aria-pressed="false" data-label-pause="${esc(a.pause)}" data-label-play="${esc(a.play)}" aria-label="${esc(a.pause)}">${icon("pause", "ic-pause")}${icon("play", "ic-play")}</button>
    <p class="demo-hint">${esc(a.hint)}</p>
  </div>
  </div></div>`;
}
