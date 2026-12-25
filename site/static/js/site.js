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

  /* Hero demo: three phases of a watched page, events revealed one by one. */
  function initDemo() {
    const demo = document.querySelector("[data-demo]");
    const list = document.querySelector(".phases");
    if (!demo || !list) return;

    const tabs = Array.from(list.querySelectorAll('[role="tab"]'));
    const feeds = tabs.map((tab) => document.getElementById(tab.getAttribute("aria-controls")));
    const pill = demo.querySelector("[data-pill]");
    const pillText = demo.querySelector("[data-pill-text]");
    const toggle = demo.querySelector("[data-demo-toggle]");
    const labels = JSON.parse(demo.getAttribute("data-status-labels") || "{}");

    const STEP = 1250;
    const LEAD = 350;
    const HOLD = 3400;

    let phase = 0;
    let elapsed = 0;
    let last = 0;
    let frame = 0;
    let visible = false;
    let userPaused = false;

    const events = (i) => Array.from(feeds[i].children);
    const duration = (i) => LEAD + events(i).length * STEP + HOLD;

    function setStatus(status) {
      if (!status || !labels[status]) return;
      pill.setAttribute("data-status", status);
      pillText.textContent = labels[status];
    }

    function statusAt(i, count) {
      let status = "healthy";
      events(i)
        .slice(0, count)
        .forEach((ev) => {
          if (ev.dataset.status) status = ev.dataset.status;
        });
      return status;
    }

    function setProgress(value) {
      tabs.forEach((tab, i) => tab.style.setProperty("--p", i === phase ? String(value) : "0"));
    }

    function render() {
      const list = events(phase);
      const shown = Math.max(0, Math.min(list.length, Math.floor((elapsed - LEAD) / STEP) + 1));
      list.forEach((ev, i) => {
        const was = ev.classList.contains("is-in");
        ev.classList.toggle("is-in", i < shown);
        if (!was && i < shown) {
          demo.dispatchEvent(new CustomEvent("farenai:step", { bubbles: true, detail: { phase, step: i } }));
        }
        // Only the newest event animates; the rest just move up.
        ev.classList.toggle("is-old", was && i < shown);
      });
      setStatus(statusAt(phase, Math.max(shown, 1)));
      setProgress(Math.min(1, elapsed / duration(phase)));
    }

    function showWhole() {
      events(phase).forEach((ev) => ev.classList.add("is-in", "is-old"));
      setStatus(statusAt(phase, events(phase).length));
      setProgress(1);
    }

    const running = () => visible && !userPaused && !reduceMotion.matches && !document.hidden;

    function tick(now) {
      frame = 0;
      if (!running()) return;
      elapsed += Math.min(now - last, 100);
      last = now;
      if (elapsed >= duration(phase)) {
        phase = (phase + 1) % tabs.length;
        elapsed = 0;
        select(phase, false);
      }
      render();
      frame = requestAnimationFrame(tick);
    }

    function sync() {
      const live = running();
      demo.classList.toggle("demo-live", !reduceMotion.matches);
      root.classList.toggle("paused", userPaused || reduceMotion.matches);
      if (live && !frame) {
        last = performance.now();
        frame = requestAnimationFrame(tick);
      } else if (!live && frame) {
        cancelAnimationFrame(frame);
        frame = 0;
      }
      if (reduceMotion.matches) showWhole();
    }

    const select = tablist(list, (index, fromUser) => {
      phase = index;
      if (fromUser) {
        elapsed = 0;
        if (userPaused || reduceMotion.matches) {
          showWhole();
          return;
        }
      }
      render();
    });

    toggle.addEventListener("click", () => {
      userPaused = !userPaused;
      toggle.setAttribute("aria-pressed", String(userPaused));
      toggle.setAttribute("aria-label", toggle.dataset[userPaused ? "labelPlay" : "labelPause"]);
      if (userPaused) showWhole();
      else {
        elapsed = 0;
        render();
      }
      sync();
    });

    new IntersectionObserver(
      (entries) => {
        visible = entries.some((entry) => entry.isIntersecting);
        sync();
      },
      { threshold: 0.2 },
    ).observe(demo);
    document.addEventListener("visibilitychange", sync);
    reduceMotion.addEventListener("change", sync);

    demo.classList.add("demo-live");
    render();
    sync();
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
