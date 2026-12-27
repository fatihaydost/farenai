(() => {
  "use strict";

  const root = document.documentElement;
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

  /** WAI-ARIA tabs: click, arrow keys, Home and End. Returns select(index). */
  function tablist(list, onSelect) {
    const tabs = Array.from(list.querySelectorAll('[role="tab"]'));
    const vertical = list.getAttribute("aria-orientation") === "vertical";
    const select = (index, fromUser) => {
      tabs.forEach((tab, i) => {
        const on = i === index;
        tab.setAttribute("aria-selected", String(on));
        tab.tabIndex = on ? 0 : -1;
        const panel = document.getElementById(tab.getAttribute("aria-controls"));
        if (panel) panel.hidden = !on;
      });
      if (onSelect) onSelect(index, fromUser);
    };
    tabs.forEach((tab, i) => {
      tab.addEventListener("click", () => select(i, true));
      tab.addEventListener("keydown", (event) => {
        const next = vertical ? "ArrowDown" : "ArrowRight";
        const prev = vertical ? "ArrowUp" : "ArrowLeft";
        let target = null;
        if (event.key === next) target = (i + 1) % tabs.length;
        else if (event.key === prev) target = (i - 1 + tabs.length) % tabs.length;
        else if (event.key === "Home") target = 0;
        else if (event.key === "End") target = tabs.length - 1;
        if (target === null) return;
        event.preventDefault();
        select(target, true);
        tabs[target].focus();
      });
    });
    return select;
  }

  /*
   * Hero demo: the app window of appmock.mjs. By itself it plays a story in three parts; a click
   * inside stops the story and works like the app. The right pane holds the app's own radar
   * (app-radar.js), fed with the same records as the list beside it.
   */
  function initDemo() {
    const demo = document.querySelector("[data-demo]");
    const list = document.querySelector(".phases");
    if (!demo || !list) return;

    // Frame and how long it stays.
    const PHASES = [
      [["l0", 2200], ["l1", 1400], ["l2", 1400], ["l3", 2800], ["l4", 900], ["l5", 5200]],
      [["w0", 1500], ["w1", 1200], ["w2", 1200], ["w3", 5600], ["w4", 5000]],
      [["h0", 1500], ["h1", 3200], ["h2", 3600], ["h3", 4600], ["h4", 3600]],
    ];
    const MARKS = { l5: "before", wc: "before", w0: "before", w1: "before", w2: "before", w3: "changed", w4: "changed", h0: "changed" };
    const SIDES = { w4: "changes", h2: "timeline", h3: "versions", h4: "versions" };

    const tabs = Array.from(list.querySelectorAll('[role="tab"]'));
    const parts = Array.from(demo.querySelectorAll("[data-f]")).map((node) => [node, node.dataset.f.split(" ")]);
    const panels = Array.from(demo.querySelectorAll("[data-side]"));
    const toggle = document.querySelector("[data-demo-toggle]");
    const pane = demo.querySelector(".m-pane");
    const marks = JSON.parse(demo.dataset.marks);

    let phase = 0;
    let step = -1;
    let elapsed = 0;
    let last = 0;
    let timer = 0;
    let settling = 0;
    let waiting = 0;
    let visible = false;
    let userPaused = false;
    let taken = false; // the visitor clicked inside; the story waits
    let frame = "";
    let side = "radar";
    let home = "l5"; // where the main source was left

    const lists = () => Array.from(demo.querySelectorAll(".m-list")).filter((node) => !node.hidden);
    const rowOf = (key) => {
      const found = lists()[0];
      return found ? Array.from(found.querySelectorAll(`[data-map-key="${key}"]`)).find((row) => row.offsetParent) : undefined;
    };
    function light(key) {
      demo.querySelectorAll("[data-lit]").forEach((row) => row.removeAttribute("data-lit"));
      const row = key ? rowOf(key) : undefined;
      if (row) row.setAttribute("data-lit", "");
      return row;
    }

    // The scene only asks its list where it is; that is whichever source's list is open.
    const listBox = { getBoundingClientRect: () => (lists()[0] || demo).getBoundingClientRect() };

    let scene = null; // the radar starts when its pane is first seen
    let shownMarks = "";
    /** A paused radar runs on until the records it was just given are up. */
    function settle() {
      clearTimeout(settling);
      window.FarenFrame.pause(false);
      settling = setTimeout(() => window.FarenFrame.pause(userPaused), 2600);
    }
    function reveal(key) {
      const row = light(key);
      const box = row && row.closest(".m-scroll");
      if (box) box.scrollTop += (row.getBoundingClientRect().top - box.getBoundingClientRect().top - box.offsetHeight / 2) / shownScale;
    }
    function showMarks() {
      if (pane.hidden || side !== "radar" || !window.FarenAppRadar) return;
      if (!scene) {
        const stage = demo.querySelector(".m-stage");
        scene = window.FarenAppRadar.createRadarScene(stage, stage.querySelector(".m-scene"), reveal, { pane: listBox, onHover: light });
      }
      const name = MARKS[frame] || (marks[frame] ? frame : "after");
      if (!scene || name === shownMarks) return;
      shownMarks = name;
      scene.setMarks(marks[name], marks.text);
      if (userPaused) settle();
    }

    function setSide(next) {
      side = next;
      demo.dataset.pane = side;
      panels.forEach((panel) => {
        panel.hidden = panel.dataset.side !== side;
      });
      const tab = side === "versions" ? "timeline" : side;
      demo.querySelectorAll(".m-tab").forEach((node) => {
        const on = node.dataset.to === tab;
        node.classList.toggle("is-on", on);
        node.setAttribute("aria-pressed", String(on));
      });
      showMarks();
    }

    function show(next, nextSide) {
      const changed = next !== frame;
      frame = next;
      demo.dataset.frame = frame;
      if (changed) {
        parts.forEach(([node, frames]) => {
          const on = frames.includes(frame);
          node.classList.toggle("is-fresh", on && node.hidden);
          node.hidden = !on;
        });
        light(null);
      }
      const isMain = !/^s|^l[0-4]$/.test(frame);
      if (isMain) home = frame;
      const here = isMain || /^l[1-4]$/.test(frame) ? "main" : frame;
      demo.querySelectorAll(".m-nav[data-go]").forEach((node) => node.classList.toggle("is-on", node.dataset.go === here));
      const pick = demo.querySelector('[data-act="pick"]');
      if (pick) pick.value = frame === "l0" ? "main" : here;
      setSide(nextSide || (/^(wc|hc)$/.test(frame) ? side : SIDES[frame] || "radar"));
      if (scene) scene.setRunning(frame === "h0" || frame === "wc" || frame === "hc");
    }

    /* ---- The story ---- */

    const total = (i) => PHASES[i].reduce((sum, [, time]) => sum + time, 0);
    const startOf = (i, name) => PHASES[i].slice(0, PHASES[i].findIndex(([at]) => at === name)).reduce((sum, [, time]) => sum + time, 0);
    /** Standing still, a part shows the frame that says the most. */
    const rest = () => startOf(phase, ["l5", "w3", "h3"][phase]);
    const isStill = () => userPaused || taken || reduceMotion.matches;

    function render() {
      let end = 0;
      const found = PHASES[phase].findIndex(([, time]) => elapsed < (end += time));
      const index = found < 0 ? PHASES[phase].length - 1 : found;
      if (index !== step) {
        step = index;
        show(PHASES[phase][step][0]);
        demo.dispatchEvent(new CustomEvent("farenai:step", { bubbles: true, detail: { phase, step } }));
      }
      const progress = isStill() ? 1 : elapsed / total(phase);
      tabs.forEach((tab, i) => tab.style.setProperty("--p", i === phase ? String(progress) : "0"));
    }

    const running = () => visible && !isStill() && !document.hidden;
    function tick(now) {
      timer = 0;
      if (!running()) return;
      elapsed += Math.min(now - last, 100);
      last = now;
      if (elapsed >= total(phase)) {
        elapsed = 0;
        select((phase + 1) % tabs.length, false);
      } else {
        render();
      }
      timer = requestAnimationFrame(tick);
    }

    function sync() {
      demo.classList.toggle("is-taken", taken);
      demo.classList.toggle("demo-live", !userPaused && !reduceMotion.matches);
      root.classList.toggle("paused", userPaused || reduceMotion.matches);
      if (window.FarenFrame) window.FarenFrame.pause(userPaused);
      const stopped = userPaused || taken;
      toggle.setAttribute("aria-pressed", String(stopped));
      toggle.setAttribute("aria-label", toggle.dataset[stopped ? "labelPlay" : "labelPause"]);
      if (running() && !timer) {
        last = performance.now();
        timer = requestAnimationFrame(tick);
      } else if (!running() && timer) {
        cancelAnimationFrame(timer);
        timer = 0;
      }
    }

    /** Plays a part from one of its frames on. */
    function play(i, from) {
      clearTimeout(waiting);
      taken = false;
      phase = i;
      elapsed = from ? startOf(i, from) : 0;
      if (userPaused || reduceMotion.matches) elapsed = from ? elapsed : rest();
      step = -1;
      mark(i);
      render();
      sync();
    }
    const mark = (i) =>
      tabs.forEach((tab, k) => {
        tab.setAttribute("aria-selected", String(k === i));
        tab.tabIndex = k === i ? 0 : -1;
      });
    const select = tablist(list, (index, fromUser) => {
      if (fromUser) {
        play(index);
      } else {
        phase = index;
        step = -1;
        render();
      }
    });

    toggle.addEventListener("click", () => {
      if (taken) {
        userPaused = false;
        play(phase);
        return;
      }
      userPaused = !userPaused;
      sync();
      render();
    });

    /* ---- The visitor ---- */

    /** From here on the window answers to clicks. Frames that are on their way somewhere arrive first. */
    function take() {
      clearTimeout(waiting);
      if (!taken) {
        taken = true;
        sync();
        tabs.forEach((tab, i) => tab.style.setProperty("--p", i === phase ? "1" : "0"));
      }
      const arrived = { l1: "l3", l2: "l3", l4: "l5", h0: "w3", h1: "h3", wc: "w3", hc: "h4" }[frame];
      if (arrived) show(arrived, side);
    }
    function go(key) {
      if (key === "main") show(home === "w4" ? "w3" : /^h[01]$/.test(home) ? "h3" : home, "radar");
      else show(key);
    }

    const ACTIONS = {
      go: (node) => go(node.dataset.go),
      side: (node) => setSide(node.dataset.to),
      /** Checking moves the story on: first the changes arrive, then the site has a new design. */
      check(node) {
        if (/^s/.test(frame)) {
          node.classList.add("is-busy");
          if (scene) scene.setRunning(true);
          waiting = setTimeout(() => {
            node.classList.remove("is-busy");
            if (scene) scene.setRunning(false);
          }, 1300);
        } else if (/^w[34]$/.test(frame)) {
          play(2);
        } else {
          const after = /^h/.test(frame) ? "h4" : "w3";
          const kept = side;
          show(after === "h4" ? "hc" : "wc", kept);
          waiting = setTimeout(() => show(after, kept), 1300);
        }
      },
      record(node) {
        const { mapKey } = node.closest("[data-map-key]").dataset;
        setSide("radar");
        light(mapKey);
        if (scene) scene.setPointed(mapKey);
      },
    };

    demo.addEventListener("click", (event) => {
      const node = event.target.closest("button[data-act]");
      if (!node) return;
      take();
      ACTIONS[node.dataset.act](node);
    });
    demo.addEventListener("change", (event) => {
      if (event.target.dataset.act !== "pick") return;
      take();
      go(event.target.value);
    });
    // Turning the radar by hand counts as well, but only once it is held.
    demo.querySelector(".m-stage").addEventListener("pointerdown", take);
    demo.addEventListener("pointerover", (event) => {
      if (event.pointerType === "touch" || !scene) return;
      const row = event.target.closest(".m-records [data-map-key]");
      if (!row && !event.target.closest(".m-list")) return;
      scene.setPointed(row ? row.dataset.mapKey : null);
      light(row ? row.dataset.mapKey : null);
    });

    /* ---- Its size ---- */

    /*
     * Scrolling to the window enlarges it to four fifths of the screen. It then stays while the page
     * scrolls on, goes back to its place and lets the page continue. Only a transform changes, so
     * nothing inside is laid out again. Screens it already fills that far and reduced motion keep the plain window.
     */
    const track = document.querySelector("[data-track]");
    const pin = track.querySelector(".demo-pin");
    const bar = track.querySelector(".demo-bar");
    const roomy = window.matchMedia("(min-width: 1101px) and (min-height: 620px)");
    const TOP = 78; // under the site's own bar
    const BAR = 62; // the names of the three parts stay below the window
    let shownScale = 1;
    let full = 1;
    let begin = 0;
    let grow = 0;
    let stay = 0;
    let isLarge = false;

    function measure() {
      const wide = (window.innerWidth * 0.8) / demo.offsetWidth;
      isLarge = roomy.matches && !reduceMotion.matches && wide > 1.05;
      if (!isLarge) {
        ["--app-h", "--pin-top"].forEach((name) => track.style.removeProperty(name));
        track.style.height = "";
        full = 1;
        place();
        return;
      }
      const room = window.innerHeight - TOP - BAR;
      const height = Math.round(Math.min(640, Math.max(560, room / wide)));
      full = Math.max(1, Math.min(wide, room / height));
      grow = window.innerHeight * 0.45;
      stay = window.innerHeight * 0.75;
      track.style.setProperty("--app-h", `${height}px`);
      track.style.setProperty("--pin-top", `${TOP}px`);
      track.style.height = `${pin.offsetHeight + stay + grow}px`;
      begin = track.getBoundingClientRect().top + window.scrollY - TOP;
      if (window.FarenFrame) window.FarenFrame.scale = full;
      place();
    }
    const ease = (v) => {
      const p = Math.min(1, Math.max(0, v));
      return p * p * (3 - 2 * p);
    };
    function place() {
      const y = window.scrollY;
      const p = isLarge ? Math.min(ease((y - begin + grow) / grow), ease((begin + stay + grow - y) / grow)) : 0;
      shownScale = 1 + (full - 1) * p;
      demo.style.transform = p > 0 ? `scale(${shownScale.toFixed(4)})` : "";
      bar.style.transform = p > 0 ? `translateY(${((shownScale - 1) * demo.offsetHeight).toFixed(1)}px)` : "";
      track.style.setProperty("--large", p.toFixed(3));
    }
    let placing = 0;
    window.addEventListener(
      "scroll",
      () => {
        if (!placing) {
          placing = requestAnimationFrame(() => {
            placing = 0;
            place();
          });
        }
      },
      { passive: true },
    );
    window.addEventListener("resize", measure);
    document.fonts?.ready.then(measure);
    new ResizeObserver(measure).observe(document.querySelector(".hero-in"));

    new IntersectionObserver(
      (entries) => {
        visible = entries.some((entry) => entry.isIntersecting);
        sync();
      },
      { threshold: 0.2 },
    ).observe(demo);
    document.addEventListener("visibilitychange", sync);
    reduceMotion.addEventListener("change", () => {
      measure();
      play(phase);
    });

    measure();
    play(0);
  }

  function initTabs() {
    document.querySelectorAll('.case-list[role="tablist"], .term-tabs[role="tablist"]').forEach((list) => {
      tablist(list);
    });
  }

  function initCopy() {
    document.querySelectorAll("[data-copy]").forEach((button) => {
      const label = button.querySelector("span");
      const original = label.textContent;
      let timer = 0;
      button.addEventListener("click", async () => {
        const panel = button.closest(".term").querySelector(".term-panel:not([hidden])");
        const text = panel ? panel.getAttribute("data-copy-text") : "";
        try {
          await navigator.clipboard.writeText(text);
        } catch {
          const area = document.createElement("textarea");
          area.value = text;
          area.setAttribute("readonly", "");
          area.style.position = "fixed";
          area.style.opacity = "0";
          document.body.append(area);
          area.select();
          document.execCommand("copy");
          area.remove();
        }
        button.classList.add("is-done");
        label.textContent = button.getAttribute("data-copied");
        clearTimeout(timer);
        timer = setTimeout(() => {
          button.classList.remove("is-done");
          label.textContent = original;
        }, 1800);
      });
    });
  }

  function initMenu() {
    const button = document.querySelector("[data-menu]");
    const links = document.getElementById("nav-links");
    if (!button || !links) return;
    const set = (open) => {
      button.setAttribute("aria-expanded", String(open));
      button.setAttribute("aria-label", button.dataset[open ? "close" : "open"]);
      links.classList.toggle("is-open", open);
    };
    button.addEventListener("click", () => set(button.getAttribute("aria-expanded") !== "true"));
    links.addEventListener("click", (event) => {
      if (event.target.closest("a")) set(false);
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && button.getAttribute("aria-expanded") === "true") {
        set(false);
        button.focus();
      }
    });
    window.matchMedia("(min-width: 901px)").addEventListener("change", (mq) => {
      if (mq.matches) set(false);
    });
  }

  function initLanguage() {
    document.querySelectorAll(".lang-opt[data-lang]").forEach((link) => {
      link.addEventListener("click", () => {
        try {
          localStorage.setItem("farenai-lang", link.dataset.lang);
        } catch {
          /* storage may be blocked; the link still works */
        }
        if (location.hash) link.href = link.href.split("#")[0] + location.hash;
      });
    });
  }

  /*
   * Flat hero radar for browsers without WebGL2, drawn like a real scope: the dots stay where they are and only the
   * sweep line turns. A dot brightens and grows as the line crosses it, then fades
   * like phosphor; a faint glow trails the line, and the red echoes (changes) flare
   * when the sweep finds them. Without the script the static scope stays in place.
   */
  function initRadar() {
    const host = document.querySelector(".hero-bg");
    if (!host || root.classList.contains("radar-3d")) return; // radar3d.js has taken over
    const canvas = document.createElement("canvas");
    canvas.className = "hero-radar";
    canvas.setAttribute("aria-hidden", "true");
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    host.append(canvas);
    root.classList.add("has-radar");

    // Same geometry as the brand scope (src/radar.mjs) in viewBox units.
    const RINGS = 9;
    const STEP = 34;
    const DENSITY = 0.42;
    const BOX = RINGS * STEP + STEP * 0.7;
    const TAU = Math.PI * 2;
    const PERIOD = 8000; // ms per turn
    const DOT_FADE = Math.PI * 1.15; // how long a dot stays lit behind the line
    const ECHO_FADE = Math.PI * 1.7; // targets linger longer
    const TRAIL = Math.PI * 0.42; // width of the glow behind the line
    const REST_ANGLE = (-40 * Math.PI) / 180; // the logo's angle, for a still frame

    const dots = [];
    for (let ring = 1; ring <= RINGS; ring += 1) {
      const radius = ring * STEP;
      const count = Math.max(6, Math.round(radius * DENSITY));
      for (let k = 0; k < count; k += 1) {
        const angle = (k / count) * TAU - Math.PI;
        dots.push({ x: radius * Math.cos(angle), y: radius * Math.sin(angle), angle });
      }
    }
    const echoes = [
      { ring: 4, deg: -62 },
      { ring: 7, deg: -148 },
      { ring: 6, deg: 24 },
    ].map(({ ring, deg }) => {
      const angle = (deg * Math.PI) / 180;
      return { x: ring * STEP * Math.cos(angle), y: ring * STEP * Math.sin(angle), angle };
    });

    // Colours come from CSS (they follow light and dark); the canvas normalises them.
    const toRgb = (value) => {
      ctx.fillStyle = "#000";
      ctx.fillStyle = value;
      const normal = ctx.fillStyle;
      if (normal.startsWith("#")) {
        const n = parseInt(normal.slice(1, 7), 16);
        return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
      }
      return (normal.match(/[\d.]+/g) || ["0", "0", "0"]).slice(0, 3).map(Number);
    };
    const rgba = ([r, g, b], alpha) => `rgba(${r}, ${g}, ${b}, ${alpha})`;
    let colour = [29, 75, 67];
    let echo = [224, 48, 78];
    let scale = 1;
    let size = 0;
    const readColours = () => {
      colour = toRgb(getComputedStyle(host).color);
      echo = toRgb(getComputedStyle(root).getPropertyValue("--echo").trim() || "#e0304e");
    };

    function resize() {
      const css = host.clientWidth;
      const ratio = Math.min(window.devicePixelRatio || 1, 1.25);
      size = Math.round(css * ratio);
      canvas.width = size;
      canvas.height = size;
      scale = size / (BOX * 2);
    }

    const behind = (sweep, angle) => {
      let delta = (sweep - angle) % TAU;
      if (delta < 0) delta += TAU;
      return delta;
    };

    function draw(sweep) {
      const c = size / 2;
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, size, size);
      ctx.setTransform(scale, 0, 0, scale, c, c);

      // Phosphor glow trailing the line.
      if (ctx.createConicGradient) {
        const glow = ctx.createConicGradient(sweep - TRAIL, 0, 0);
        glow.addColorStop(0, rgba(colour, 0));
        glow.addColorStop(TRAIL / TAU, rgba(colour, 0.16));
        glow.addColorStop(Math.min(1, TRAIL / TAU + 0.001), rgba(colour, 0));
        glow.addColorStop(1, rgba(colour, 0));
        ctx.fillStyle = glow;
        ctx.beginPath();
        ctx.arc(0, 0, RINGS * STEP + STEP * 0.5, 0, TAU);
        ctx.fill();
      }

      // Fixed dots: lit and large right behind the line, small and dim further back.
      ctx.fillStyle = rgba(colour, 1);
      for (const dot of dots) {
        const f = Math.max(0, 1 - behind(sweep, dot.angle) / DOT_FADE);
        const eased = f * f * (3 - 2 * f);
        ctx.globalAlpha = 0.2 + eased * 0.8;
        ctx.beginPath();
        ctx.arc(dot.x, dot.y, 0.9 + eased * 2.4, 0, TAU);
        ctx.fill();
      }

      // Echoes flare when the sweep finds them.
      for (const target of echoes) {
        const f = Math.max(0, 1 - behind(sweep, target.angle) / ECHO_FADE);
        ctx.fillStyle = rgba(echo, 1);
        ctx.globalAlpha = 0.06 + f * 0.26;
        ctx.beginPath();
        ctx.arc(target.x, target.y, STEP * (0.42 + (1 - f) * 0.18), 0, TAU);
        ctx.fill();
        ctx.globalAlpha = 0.25 + f * 0.75;
        ctx.beginPath();
        ctx.arc(target.x, target.y, STEP * 0.2, 0, TAU);
        ctx.fill();
      }

      // The sweep line and the centre.
      ctx.globalAlpha = 0.85;
      ctx.strokeStyle = rgba(colour, 1);
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.moveTo(0, 0);
      const reach = RINGS * STEP * 1.04;
      ctx.lineTo(reach * Math.cos(sweep), reach * Math.sin(sweep));
      ctx.stroke();
      ctx.fillStyle = rgba(colour, 1);
      ctx.beginPath();
      ctx.arc(0, 0, STEP * 0.18, 0, TAU);
      ctx.fill();
      ctx.globalAlpha = 1;
    }

    let visible = true;
    let frame = 0;
    let last = 0;
    let angle = REST_ANGLE;
    const moving = () => visible && !document.hidden && !reduceMotion.matches && !root.classList.contains("paused");

    function tick(now) {
      frame = 0;
      if (!moving()) return;
      const dt = Math.min(now - last, 100);
      if (dt >= 30) {
        // about 30 frames a second is plenty for a background
        angle = (angle + (dt / PERIOD) * TAU) % TAU;
        last = now;
        draw(angle);
      }
      frame = requestAnimationFrame(tick);
    }
    function sync() {
      if (moving() && !frame) {
        last = performance.now();
        frame = requestAnimationFrame(tick);
      } else if (!moving() && frame) {
        cancelAnimationFrame(frame);
        frame = 0;
      }
    }

    readColours();
    resize();
    draw(angle);
    new ResizeObserver(() => {
      resize();
      draw(angle);
    }).observe(host);
    new IntersectionObserver((entries) => {
      visible = entries.some((entry) => entry.isIntersecting);
      sync();
    }).observe(host);
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
      readColours();
      draw(angle);
    });
    document.addEventListener("visibilitychange", sync);
    reduceMotion.addEventListener("change", sync);
    // The demo's pause button toggles .paused on <html>; follow it.
    new MutationObserver(sync).observe(root, { attributes: true, attributeFilter: ["class"] });
  }

  initRadar();
  initDemo();
  initTabs();
  initCopy();
  initMenu();
  initLanguage();
})();
