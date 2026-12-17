---
name: CronRack
description: A quiet monitoring console for your homelab; colour appears only where something needs you.
colors:
  light-bg: "#f4f5f7"
  light-panel: "#ffffff"
  light-panel-2: "#f9fafb"
  light-line: "#e2e4e9"
  light-text: "#15171c"
  light-text-muted: "#4d525c"
  light-text-faint: "#5c6170"
  light-red: "#b8261b"
  light-yellow: "#8a5d00"
  dark-bg: "#0c0d10"
  dark-panel: "#131519"
  dark-panel-2: "#181a1f"
  dark-line: "#23262d"
  dark-text: "#e7e8eb"
  dark-text-muted: "#a4a8b2"
  dark-text-faint: "#8b8f99"
  dark-red: "#ff6b5e"
  dark-yellow: "#e8b13c"
  brand-orange: "#e4581c"
  brand-orange-dark: "#f26b2e"
  primary-orange: "#f47b20"
typography:
  overview-answer:
    fontFamily: "Inter, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "20px"
    fontWeight: 600
  body:
    fontFamily: "Inter, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "13.5px"
    fontWeight: 400
  label:
    fontFamily: "Inter, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "11.5px"
    fontWeight: 500
  code:
    fontFamily: "JetBrains Mono, ui-monospace, monospace"
    fontSize: "13px"
    fontWeight: 400
rounded:
  key: "4px"
  panel: "6px"
spacing:
  space-1: "4px"
  space-2: "8px"
  space-3: "12px"
  space-4: "16px"
  space-6: "24px"
  bar: "48px"
---

# Design System: CronRack

## Overview

**Creative North Star: "The Quiet Console"**

CronRack looks like a monitoring console (Grafana, Zabbix) without the noise: flat panels,
1px hairlines, dense tables with 36px rows and tabular numbers. Nothing asks for attention unless
the rule engine says it should. When it does, the signal is a word in red or yellow and, in the
problems table, a 3px edge in the same colour. Everything else is neutral ink on a light or dark
ground.

There is one skin, **Console**, with Light, Dark and System themes (Settings > Appearance;
`theme-init.js` sets `data-theme` before first paint). Glass and Legacy were retired in Dec 2026.

**Key characteristics:**
- Flat surfaces: no shadows, no blur, no gradients, no glows. Radius 4px (keys, fields) and 6px
  (panels) at most.
- Status is always a word ("Needs you", "Heads up", "OK", "Offline", "Waiting"). Colour only for
  red and yellow. OK, offline and waiting stay grey.
- Orange has four jobs: the logo bars, the focus ring, the current nav item's underline and the
  primary key (orange fill, ink text). The current nav item is also bold and full text colour,
  so the orange is never the only cue; in forced colours only it keeps an underline. Other chosen / on states (checked box, switch on, tabs
  inside a page) are ink (`--key`), not orange.
- Status is never the fill of a key. Red and yellow are a word, a 3px row edge, a meter bar or a
  chart mark, so the orange primary key, the only orange fill, can't read as a status.
- Numbers are tabular. Sparklines and meter fills are neutral grey (`--spark`); they turn red or
  yellow only when the server says that rule's limit is passed.
- Motion is minimal (key and chevron transitions, the toast fade) and all of it goes off with
  Reduce animations or `prefers-reduced-motion`.

## Colors

All colours live in `tokens.css` (`:root, [data-theme="light"]` and `[data-theme="dark"]`);
components and pages use tokens only (a test fails on a hex or rgb() value there).

- `--bg`, `--panel`, `--panel-2` (table heads, the peek), `--hover`: grounds.
- `--line` (hairlines), `--line-2` (key edges), `--line-input` (field, checkbox and switch edges,
  at least 3:1).
- `--text`, `--text-muted`, `--text-faint`: all at least 4.5:1 on every ground in both themes.
- `--red`, `--yellow`: status only, at least 4.5:1 as text.
- `--brand` (logo bars, the current nav item's 2px underline; at least 3:1 on every ground),
  `--focus` (the 2px focus ring, at least 3:1).
- `--primary` / `--on-primary`: the primary key. `#f47b20` in both themes with ink text (6.6:1
  light, 7.1:1 dark, still 4.5:1 at the hover fade). CIEDE2000 at least 15 from `--red` and
  `--yellow` in both themes (27.8 / 25.6 light, 17.8 / 20.4 dark). White text on orange is not
  allowed: it needs a darker orange that drifts toward red.
- `--key` / `--on-key`: every other "on" state (checked box, switch on).

## Typography

Inter 4.1 (self-hosted) for the interface, JetBrains Mono for code. Body 13.5px. Table heads and
labels 11.5px in `--text-faint`. The overview's one visible line is the answer ("2 things need
you" / "All good") at 20px; every other overview section has a visually hidden `<h2>`.

## Layout

- Top bar 48px, sticky. On phones the nav is a bottom bar; from 900px it sits in the top bar.
- Normal pages max 760px wide; the overview uses the full page width (max 1600px).
- Overview, top to bottom: the head (Butter the Cat at 80px, bottom-aligned with the answer and
  its subline; Check all and Add host on the right), then the main column: the network strip,
  the problems table, the hosts table (host rows, then cluster rows). The rail (pending updates
  and containers running, then "While you were away") sits right of the main column from 1200px
  and under it below that.
- Hosts table columns hide by width: phones keep Host, Status, Disk; below 900px CPU and Memory
  go; Updates and Containers go below 1100px and again between 1200 and 1439px (the rail takes
  320px). The box scrolls sideways rather than clip a column.
- Reading order is visual order: no CSS `order` anywhere.

## Components

- **Keys** (`.btn`): 32px (36px in the overview head, 44px on coarse pointers), 4px radius,
  hairline edge. `.btn--primary` is ink. Icon keys are square.
- **Tables** (`.ctable`): `th` head row on `--panel-2`, 36px body rows, hairline separators,
  right-aligned numbers, hover tint.
- **Status word** (`.st`): plain text; `.st--red` and `.st--yellow` take the colour, the rest
  stay muted. Never a pill, never a dot.
- **Problems row** (`.prob`): severity word with a 3px inset edge in its colour, subject link,
  what is wrong, how long (from the last status change; blank when none is on record).
- **Host row + peek**: name links to the host page; the chevron key (`aria-expanded`,
  `aria-controls`) opens a second row with the issues, metrics, Check now and Open host. Escape
  closes it. Refreshes keep open peeks open and focus on the same control.
- **Sparkline** (`svg.spark`): 120 x 24, a path of numbers only (`metrics.sparks`), 48 slices of
  30 minutes, gaps where there is no data.
- **Meters**: native `<meter>`, 4px, grey; `meter--amber` / `meter--red` from the server.
- **Network strip**: state in words, the chain of line icons (grey; a down or slow point takes
  its colour next to its word), then Internet latency with its 24 h line, DNS and loss.
- **Tabs** (host page, `tabs.js`): words with a 2px ink underline on the current one.
- **Loader**: three short grey bars.

## Do's and Don'ts

### Do:
- **Do** keep text at least 4.5:1 and UI edges at least 3:1 in both themes.
- **Do** pair every status colour with a word.
- **Do** keep touch targets at least 44 x 44px on coarse pointers.
- **Do** build dynamic markup from `<template>` clones with `textContent` / `setAttribute`, and
  check SVG path and points values against a numbers-only pattern before setting them.
- **Do** keep fonts self-hosted (Inter, JetBrains Mono).

### Don't:
- **Don't** add status dots, LEDs, lamps or glows.
- **Don't** put visible section titles on the overview.
- **Don't** put pills behind labels.
- **Don't** use orange for status or for "on" states, beyond the primary key and the current nav
  item's underline. Don't fill a key with red or yellow.
- **Don't** use emoji; use inline SVG line icons.
- **Don't** write inline `style=""`, `<script>` or `on*=` handlers (strict CSP).
