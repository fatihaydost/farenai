---
name: FarenAI
description: Calm botanical web-monitoring workspace combining crisp tabular records with a halftone radar stage.
colors:
  pine-primary: "#154038"
  sage-primary-dark: "#6da499"
  vermilion-mark: "#e0304e"
  crimson-accent-text: "#9e1230"
  coral-accent-dark: "#f8606f"
  sage-canvas: "#dadcd4"
  sage-surface: "#e2e4dc"
  sage-surface-alt: "#ced1c8"
  sage-sidebar: "#c7cbc2"
  sage-border: "#acb3ab"
  night-canvas: "#141a19"
  night-surface: "#1b2221"
  night-surface-alt: "#2a3331"
  night-sidebar: "#101514"
  night-shell: "#0e1312"
  night-border: "#3a4442"
  ink-primary: "#111817"
  ink-muted: "#3a4643"
  ink-faint: "#44514e"
  mist-primary: "#f1f4f3"
  mist-muted: "#9ab0aa"
  mist-faint: "#8a9f99"
  emerald-ok: "#055d47"
  amber-warn: "#704504"
  rust-danger: "#922d1c"
typography:
  display:
    fontFamily: "Google Sans Flex, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, Segoe UI, Roboto, sans-serif"
    fontSize: "2rem"
    fontWeight: 600
    lineHeight: 1.2
    letterSpacing: "-0.02em"
  headline:
    fontFamily: "Google Sans Flex, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, Segoe UI, Roboto, sans-serif"
    fontSize: "1.375rem"
    fontWeight: 600
    lineHeight: 1.25
    letterSpacing: "-0.01em"
  title:
    fontFamily: "Google Sans Flex, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, Segoe UI, Roboto, sans-serif"
    fontSize: "1rem"
    fontWeight: 500
    lineHeight: 1.4
  body:
    fontFamily: "Google Sans Flex, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, Segoe UI, Roboto, sans-serif"
    fontSize: "0.875rem"
    fontWeight: 400
    lineHeight: 1.5
  caption:
    fontFamily: "Google Sans Flex, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, Segoe UI, Roboto, sans-serif"
    fontSize: "0.8125rem"
    fontWeight: 400
    lineHeight: 1.45
  micro:
    fontFamily: "Google Sans Flex, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, Segoe UI, Roboto, sans-serif"
    fontSize: "0.75rem"
    fontWeight: 500
    lineHeight: 1.35
  code:
    fontFamily: "ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, Liberation Mono, monospace"
    fontSize: "0.8125rem"
    fontWeight: 400
    lineHeight: 1.45
rounded:
  sm: "5px"
  md: "8px"
  lg: "10px"
  pane: "16px"
  card: "24px"
  pill: "999px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "14px"
  lg: "20px"
  xl: "28px"
components:
  button-primary:
    backgroundColor: "{colors.pine-primary}"
    textColor: "#eef3f1"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "0 14px"
    height: "36px"
  button-subtle:
    backgroundColor: "{colors.sage-surface-alt}"
    textColor: "{colors.ink-primary}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "0 14px"
    height: "36px"
  nav-pill-active:
    backgroundColor: "#e1e4dc"
    textColor: "#0f302a"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "5px 10px"
    height: "34px"
  input-field:
    backgroundColor: "{colors.sage-surface}"
    textColor: "{colors.ink-primary}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "0 12px"
    height: "40px"
  record-row:
    backgroundColor: "{colors.sage-canvas}"
    textColor: "{colors.ink-primary}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "9px 10px"
---

# Design System: FarenAI

## Overview

**Creative North Star: "The Botanical Observatory"**

FarenAI is an operational watchtower built for people who monitor changing public pages without wanting dashboard noise. Routine checks that find nothing new stay quiet so attention goes exclusively to verified additions, edits, and broken extractors. Rather than boxing every list item into stacked cards, the workspace uses subtle tonal shifts between a grounded pine-slate navigation rail, an inset rounded main canvas, and a matte halftone radar stage.

The visual world (Set A: Offset Stone / Muted Sage in light mode, Offset Night in dark mode) draws from printed technical charts on low-glare sage paper and dim phosphor observatory instruments. Both themes avoid pure stark white and pure black; every surface carries a quiet green-mineral undertone that keeps multi-hour reading comfortable.

**Key Characteristics:**
- Quiet operational calm: healthy sources omit redundant badges and boxes so anomalies stand out immediately.
- Dual-theme botanical parity: low-glare Muted Sage light surfaces and Offset Night dark surfaces share one semantic token contract.
- Single-accent discipline: deep pine handles navigation and action, while vermilion-crimson is reserved strictly for new or changed record echoes.
- Integrated halftone radar and group dome: WebGL2/2D stages stay synchronized with live theme tokens and pause automatically when hidden or under reduced motion.

## Colors

All component colors come exclusively from semantic CSS custom properties in `frontend/src/styles/tokens.css`, mirrored across `:root`, `[data-theme="dark"]`, and `@media (prefers-color-scheme: dark)`.

### Primary
- **Deep Pine** (`#154038` light / `#6da499` dark): Primary actions, links, focus outlines, carets, and active source links.
- **On-Primary Ink** (`#eef3f1` light / `#0b1110` dark): High-contrast foreground paired with solid primary controls (`10.28:1` light, `6.73:1` dark).

### Secondary
- **Vermilion Echo** (`#e0304e` mark only): Single-dot brand mark echo, 2px changed-row edge bar, and radar change pins.
- **Accessible Crimson / Coral** (`#9e1230` light / `#f8606f` dark): Readable change-signal text and unread badges (`5.86:1` light, `5.79:1` dark).

### Neutral
- **Warm Broken-White Sage Ground** (`#dadcd4` unified inset canvas and radar stage, `#e2e4dc` surface, `#ced1c8` subtle surface, `#c7cbc2` sidebar, `#acb3ab` border): Low-glare daytime palette.
- **Offset Night Ground** (`#141a19` canvas, `#1b2221` surface, `#2a3331` subtle surface, `#101514` sidebar, `#0e1312` shell, `#3a4442` border): Deep mineral night palette.
- **Mineral Ink & Mist** (`#111817` / `#3a4643` / `#44514e` light; `#f1f4f3` / `#9ab0aa` / `#8a9f99` dark): Primary, secondary, and placeholder ink, all verified at `>= 4.79:1` WCAG AA.

### Semantic Status
- **Botanical Emerald** (`#055d47` light / `#3fc6a0` dark): Verified connection and completed check feedback.
- **Warm Ochre** (`#704504` light / `#e59b37` dark): Stale, suspect, or unavailable sandbox warnings.
- **Mineral Rust** (`#922d1c` light / `#fe846e` dark): Operational errors and destructive actions.

### Named Rules
**The Vermilion Echo Rule.** Never assign `#e0304e` to normal body or label text. Reserve `#e0304e` strictly for non-text marks (dots, 2px accents, icons) and pair readable change text with `--accent-text` (`#9e1230` light, `#f8606f` dark).

**The Distinct Danger Rule.** Keep operational failure and destructive actions (`--danger`: `#922d1c` light, `#fe846e` dark) visually distinct from verified record changes (`--accent-text`), so a broken source never reads like fresh data.

**The One Active Pill Rule.** Navigation items, settings tabs, right-pane tabs, and segmented controls share one elevated botanical active pill (`--nav-pill-bg`, `--nav-pill-text`, `--nav-pill-shadow`) over quiet recessed tracks (`--band-hair`).

## Typography

**Display & Body Font:** Self-hosted variable `"Google Sans Flex"` (`400` to `700` weight, optical sizing enabled via `font-optical-sizing: auto`, preloaded in `index.html`, zero external CDN font requests) with system sans fallback. **Code & Technical Values:** System monospace stack (`ui-monospace`, `SFMono-Regular`, `Menlo`, `Consolas`).

### Hierarchy
- **Display** (`600`, `2rem`, line-height `1.2`, tracking `-0.02em`): Today hero headline and top-level view headings (`1.75rem` on mobile).
- **Headline** (`600`, `1.375rem`, line-height `1.25`, tracking `-0.01em`): Source and group titles, modal sheet headings.
- **Title** (`500`, `1rem`, line-height `1.4`): Dialog headers, lead summaries, section heads (`1.0625rem` on mobile).
- **Body** (`400`, `0.875rem`, line-height `1.5`): Record titles, list items, settings labels, and form controls (`1rem` on mobile so touch inputs stay zoom-safe).
- **Caption** (`400`, `0.8125rem`, line-height `1.45`): Timestamps, helper hints, metadata rows, and secondary descriptions (`0.875rem` on mobile).
- **Micro** (`500`, `0.75rem`, line-height `1.35`): Section labels, badges, counts, and radar ring labels (`0.8125rem` on mobile).

All sizes use `rem` so browser accessibility font scaling works seamlessly alongside page zoom. Numeric counters and timestamps apply `.num` (`font-variant-numeric: tabular-nums`), headings use `text-wrap: balance`, and descriptions use `text-wrap: pretty`.

## Layout

- **Desktop Frame (`>= 1160px`):** Collapsible `256px` sticky navigation sidebar over `--shell-bg` framing an inset rounded (`16px`) `.main` canvas (`calc(100dvh - 16px)`). Source and group pages split horizontally into a resizable record list (`clamp(340px, var(--list-share, 36%), calc(100% - 420px))`) and a right-hand radar/inspector pane separated by an 11px interactive `role="separator"` drag handle.
- **Tablet / Stacked (`721px` to `1159px`):** Sticky halftone radar stage (`clamp(270px, 40svh, 460px)`) sits above a rounded sheet `.map-pane` that glides over its lower edge.
- **Mobile (`<= 720px`):** Full-bleed ground with a `60px` sticky top bar (`.mbar`), fixed 4-tab bottom navigation bar (`66px + env(safe-area-inset-bottom)`), left slide-over menu drawer, and 16px horizontal content rails.
- **Control Sizing Rhythm:** One clear sizing rule across the app: `36px` height for buttons and selects with a fine pointer (`min-width: 721px` and `pointer: fine`), and `44px` touch floor on mobile (`<= 720px`).

## Elevation & Depth

FarenAI relies primarily on quiet tonal layering (`--shell-bg` -> `--bg` -> `--surface`) rather than heavy borders. Shadows carry downward offset and soft blur, tinted from `--bi-neutral-950` in light mode and deep dark tones in night mode.

**Shadow Vocabulary:**
- **Inset Canvas Frame (`--inset-shadow`):** `0 2px 10px rgba(14, 28, 25, 0.08)` light / `0 2px 12px rgba(0, 0, 0, 0.28)` dark, paired with a 1px `--inset-border` and top hairline `--inset-sheen`.
- **Floating Popovers (`--shadow-pop`):** `0 10px 30px color-mix(in srgb, var(--bi-neutral-950) 16%, transparent)` light / `0 12px 32px rgba(0, 0, 0, 0.5)` dark for model pickers and overflow menus.
- **Modal Dialogs (`--dialog-shadow`):** `0 24px 64px color-mix(in srgb, var(--bi-neutral-950) 24%, transparent)` light / `0 24px 64px rgba(0, 0, 0, 0.52)` dark over `--drawer-backdrop`.
- **Active Nav Pill (`--nav-pill-shadow`):** Subtle 1px inset botanical ring plus 1px top highlight and soft 2px lift.

## Shapes

Corner radii follow a compact, predictable scale in `tokens.css`:
- **Controls (`5px` `--radius-sm`, `8px` `--radius-md`, `10px` `--radius-lg`):** Inputs, buttons, nav pills, segmented tracks, and record rows stay crisp and understated.
- **Workspace Containers (`16px` `--radius-pane`, `24px` `--radius-card`):** Main inset canvas, mobile bottom sheets, and sign-in showcase frame.
- **Circular & Pill Controls (`999px` `--radius-pill`, `50%` `--radius-dot`):** Toggle switches, filter chips, mobile FAB, and status dots.

## Components

### Buttons
Quiet operational buttons carry one clear primary weight per view; secondary controls stay low-contrast until hovered.
- **Primary (`.btn.primary`, `.phone-fab`):** Filled with `--primary` and `--on-primary`, `8px` radius, `36px` desktop / `44px` mobile height, `scale(0.98)` active feedback, `0.6` opacity when disabled.
- **Subtle Action (`.nav-new`, `.pane-head .btn.primary`):** Botanical tint `--cta-subtle-bg` with `1px` `--cta-subtle-border` and `--cta-subtle-text`, stepping to `--cta-subtle-hover` on hover.
- **Quiet / Danger (`.btn.quiet`, `.btn.danger`):** Neutral surface fill (`--surface-alt` -> `--border` on hover); destructive text uses `--danger` over transparent or `--band-danger-press`.

### Segmented Controls & Tabs
Uniform botanical pill selectors inside recessed `--band-hair` tracks so active state reads identically in light and dark themes.
- **Track (`.seg`, `.actions-filter-bar`, mobile `.tabs--page`, mobile `.xray-tabs`):** `3px` padding, `10px` radius, `--band-hair` background.
- **Active Segment (`.seg-btn.is-active`, `[aria-selected="true"]`):** `--nav-pill-bg` fill, `--nav-pill-text` foreground, `--nav-pill-shadow`, flush `2px` `--focus` outline (`outline-offset: -2px`) on keyboard focus.

### Navigation Tree
Single vertical alignment rail (`18px` icon center, `38px` label start) connecting primary routes, collapsible groups, and member sources.
- **Active Item (`[aria-current="page"]`):** `--nav-pill-bg`, `--nav-pill-text`, `--nav-pill-icon`, `--nav-pill-shadow`.
- **Healthy vs Troubled Sources:** Calm sources hide redundant checkmarks and secondary metadata; warnings, errors, and awaiting approvals surface concise status icons and one-line explanations.

### Inputs & Selects
Clean bordered inputs (`1px solid var(--border)` on `--surface` or quiet `--row-hover` search wells) with themed carets (`--primary`) and accessible placeholders (`--faint` at `opacity: 1`).
- **States:** Focus rings use `2px solid var(--focus)`, invalid fields display `border-color: var(--danger)` with `aria-invalid="true"` and `aria-describedby` linking to the `role="alert"` message, and disabled fields step to `0.7` opacity with `not-allowed` cursor.

### Record Rows
Borderless scannable rows inside a `720px` max-width reading column; hover bleed extends 10px horizontally without shifting text alignment.
- **New / Changed Rows (`.card--new`, `.card--changed`):** Soft `--change-bg` tint (`45%` mix) with a subtle `1px` `--mark` inset border and `500` title weight.

### Signature Component: Halftone Radar & Group Dome
Decorative (`aria-hidden`) WebGL2 point-cloud disc (for single sources) and spherical dome (for groups) synchronized to the text list beside it.
- **Interaction:** Pointer hover cross-lights the matching record row; drag rotates smoothly with `touch-action: pan-y` on mobile and cleans up on `lostpointercapture` and window `blur`; `prefers-reduced-motion: reduce` switches to a calm static render while keeping vestibular-safe opacity-pulse feedback on active `.spin` check buttons.

## Do's and Don'ts

### Do:
- **Do** consume semantic CSS tokens from `tokens.css` across all stylesheets and keep zero hardcoded color or font literals in components.
- **Do** maintain `>= 4.5:1` contrast for body, muted, and placeholder text across both Muted Sage light and Offset Night dark themes.
- **Do** keep `rem` font tokens and `36px` fine-pointer / `44px` coarse-touch control sizing consistent across views.
- **Do** preserve the calm single-list layout on group pages and hide redundant "healthy" chrome so only changes and failures demand attention.
- **Do** keep icons within the single 16x16 `stroke-width="1.75"` inline SVG set in `Icons.tsx`.

### Don't:
- **Don't** assign `#e0304e` (`--mark`) to normal readable text or use change-signal crimson for operational errors (`--danger`).
- **Don't** introduce nested card clutter, decorative glassmorphism, gradient text, or heavy box borders around every list row.
- **Don't** attach inline `style={...}` attributes in TSX components or load external fonts, scripts, or CDN assets.
- **Don't** animate layout-heavy properties inside `requestAnimationFrame` or read DOM `offsetWidth` during frame draw loops.
- **Don't** kill active loading indicators to static invisibility under `prefers-reduced-motion: reduce`; provide a non-rotating busy cue instead.
