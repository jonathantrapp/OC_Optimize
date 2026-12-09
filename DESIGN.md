# OC Optimize — Design System

This document is binding for every screen of the desktop application (`oc_optimize_gui`). If you change a token or pattern, change it here first, then in `oc_optimize_gui/theme.py`. The code reads every color, size and spacing value from that one module. Widgets never hardcode a hex value or a pixel size.

## 1. Identity

OC Optimize is a measurement instrument, not a consumer app. The references are bench equipment and the tools enthusiasts already trust: OCCT's dense test panels, GPU-Z's label/value sheets, HWiNFO's sensor tables, Fan Control's curve editor, and oscilloscope trace colors.

Principles, in priority order:

1. **Provenance first.** Every number shows where it came from: simulated, emulated, measured on this card, or validated by a passed test. That is never implied; it is always shown.
2. **Safety state is always visible.** The support level, emergency-stop latch, watchdog and gate status sit in fixed chrome. No screen can hide them.
3. **Density with order.** Many values per screen, arranged on a strict grid with aligned numerals. Whitespace separates groups. It is not decoration.
4. **The graph is the interface.** Curves and traces are precise. They show axes with units, gridlines at round values, readouts at the cursor, and no smoothing that changes data.
5. **Quiet chrome, loud exceptions.** Neutral surfaces. Color is reserved for data traces and state. A fault is the most visible thing on screen.

Things we don't use: gradients, glows, drop shadows, glassmorphism, rounded "cards" floating on a background, purple or neon accents, emoji, illustration, marketing copy, decorative animation, and oversized headings.

### 1.1 Mark

The product mark (`oc_optimize_gui/brand.py`, drawn in code) is a stepped V/F trace climbing to a flat cap tick: the shape of a tuned curve. It is amber `#E8C547` on a graphite plate `#1C2023`, square with a 2 px radius at icon sizes, and it is the only place amber is used decoratively. It appears in the window/taskbar icon (16–256 px, `.ico` written by `brand.write_icon_files`) and at the top of the navigation rail beside the wordmark and version. No other branding is shown inside pages.

## 2. Framework decision

Qt Widgets (PySide6 6.12), not Qt Quick/QML.

- Dense tabular data (trial history, sensor sheets) maps directly to `QTableView` plus models with no delegate overhead.
- Charts are custom `QPainter` widgets. They give exact control over axes and hit-testing and run without a scene graph or the QtCharts module (which isn't in PySide6-Essentials).
- Lower idle memory and no GPU context. That matters for an app that runs beside games and benchmarks it's measuring.
- A native Windows look with the Fusion style as a neutral, fully stylable base.

## 3. Color tokens

The dark theme is the default; the light theme uses the same role names (section 3.4). All text and background pairs below meet WCAG 2.2 AA (contrast ratios in brackets, measured against `surface`).

### 3.1 Neutrals
| Token | Dark | Role |
|---|---|---|
| `bg` | `#121415` | Window background, gaps between panels |
| `surface` | `#181B1D` | Panels, tables, plot areas |
| `surface_alt` | `#1E2225` | Alternating table rows, header strips, input fields |
| `surface_raised` | `#252A2E` | Hovered rows, pressed buttons, menus |
| `border` | `#2F353A` | Panel outlines, separators, input borders |
| `grid` | `#24292D` | Plot gridlines |
| `text` | `#E4E7E5` | Primary text and values [13.9:1] |
| `text_dim` | `#A0A8AC` | Labels, units, secondary text [7.0:1] |
| `text_faint` | `#737B80` | Disabled text, tertiary metadata [4.1:1, never used for required information] |

### 3.2 Interactive and state
| Token | Dark | Role |
|---|---|---|
| `accent` | `#4FA3E0` | Focus ring, selection, the primary action, links. Only on things that respond to input [6.4:1] |
| `accent_dim` | `#1F3A50` | Selected-row background, active nav item |
| `ok` | `#5BBF74` | Passed, within limit [7.6:1] |
| `warn` | `#E0B03E` | Approaching a limit, inconclusive, stale data [9.4:1] |
| `fault` | `#E5574F` | Failed, limit tripped, e-stop latched [5.0:1] |
| `fault_bg` | `#3A1C1B` | Background of the fault banner |

State color is never the only cue. Every state also carries a text label (`PASS`, `FAIL`, `INCONCLUSIVE`, `LATCHED`), and a status glyph from the geometric set in 6.3 where space allows.

### 3.3 Trace palette (charts only)
Oscilloscope-derived and assigned to one quantity across every chart:

| Token | Color | Quantity |
|---|---|---|
| `trace_clock` | `#E8C547` | Core clock (MHz) |
| `trace_voltage` | `#4FC8D9` | Core voltage (mV) |
| `trace_power` | `#D9739F` | Board power (W) |
| `trace_temp` | `#EE8A4A` | Core temperature (°C) |
| `trace_hotspot` | `#E5574F` | Hotspot temperature (°C) |
| `trace_memory` | `#7CC96A` | Memory clock (MHz) |
| `trace_stock` | `#7A8388` | Stock/default curve (dashed) |
| `trace_limit` | `#E5574F` | Envelope limit lines (dashed, 1 px) |

Two traces of the same chart never share a color. Comparison series (benchmarks, A/B curves) use the first five trace colors in this order: clock, voltage, power, memory, temp.

### 3.4 Light theme
A cool paper scheme, not the grey 3D look of an older Windows utility: white working surfaces on a slightly blue-grey window, flat white controls with hairline borders, and a deeper blue for the accent so it still reads at small sizes.

`bg #EEF1F3`, `surface #FFFFFF`, `surface_alt #F5F7F8`, `surface_raised #EAF0F5`, `border #D3D9DD`, `grid #E6EAED`, `screen #FBFCFD`, `text #101518`, `text_dim #465157`, `text_faint #5E686E`, `accent #1667A8`, `accent_dim #DCEAF6`, `accent_hover #1F78BF`, `ok #1F7536`, `warn #875F00`, `fault #B3261E`, `fault_bg #FBE4E2`.

Two tokens exist so each theme can treat chrome differently. `title_bar` colors panel title strips and table headers. `control` colors button and input fills. In dark they equal `surface_alt`. In light they are white, so controls and headers read as part of the page rather than as raised grey slabs. Trace colors are darkened 25 % in L*. The theme follows the Windows app mode on start and can be overridden in Settings.

## 4. Data provenance

This is the most important visual rule in the product. There are four classes, defined in `oc_optimize_gui/provenance.py`:

| Class | Source | Badge | Treatment |
|---|---|---|---|
| `SIMULATED` | `sim.py` model or the GUI's simulated device | `SIM` — dashed outline, `text_dim` | Charts get a diagonal hatch watermark band reading "SIMULATED DATA" in the plot corner. Numbers in `text_dim` |
| `EMULATED` | the test-only NVOC emulator driving the real backend | `EMU` — dashed outline, `warn` | Same watermark, reading "EMULATED HARDWARE" |
| `MEASURED` | a read from the physical GPU (`HARDWARE_MEASURED`) | `MEAS` — solid outline, `text` | No watermark. Normal text |
| `VALIDATED` | a measured result that passed a backend validation (gate, daily-candidate tier, game hold) | `VALID` — filled `ok`, dark text, ✓ glyph | Only values whose backend record says passed. The GUI never promotes a value by itself |

- The **window title** and the **device bar** carry the session's provenance (`SIMULATED SESSION` in `warn` text for anything except a real GPU).
- Mixed tables (history) show the badge per row in a fixed-width first column.
- Exports (CSV, JSON, PNG) embed the class in the file and in the image.

## 5. Typography

System fonts only. **Segoe UI Variable** with its optical cuts: Text for UI text, Display for the large live readouts and page titles, Small for captions where the platform exposes it; falling back to Segoe UI. Numbers that change use the same family with **tabular figures** (`tnum`), so columns align without switching to a monospace face. **Cascadia Mono** is used only for logs and raw JSON. Sizes are in points, so Windows text scaling and per-monitor DPI apply automatically. All roles come from `theme.font(role)`; widgets never build a `QFont` themselves.

The scale is Major Second (1.125) on a 9.5 pt base. Dense data UI isn't prose: the 16 px body minimum for reading text doesn't apply to label/value sheets. 9.5 pt (≈ 12.7 px at 100 %) matches HWiNFO and GPU-Z density at desk distance, and the OS scale factor multiplies it.

| Role | Size | Weight / cut | Figures | Use |
|---|---|---|---|---|
| `caption` | 8.5 pt | 400 | proportional | Axis tick labels, units, table headers, badges |
| `caption_num` | 8.5 pt | 400 | tabular | Readout statistics, chart value boxes, comparison values |
| `body` | 9.5 pt | 400 Text | proportional | Labels, table cells, buttons, menus |
| `value` | 9.5 pt | 400 Text | tabular | Numeric cells, sheet values, spin boxes |
| `section` | 10.5 pt | 600 | proportional | Panel titles, guided step titles (uppercase is not used) |
| `page` | 12 pt | 600 Display | proportional | Page title in the page header strip (one per screen) |
| `readout` | 16 pt | 350 Semilight Display | tabular | The six live readouts on Monitor |
| `brand` | 11.5 pt | 600 Display | proportional | Wordmark in the navigation rail only |

Rules:
- Numbers are right-aligned in tables, with units in a separate column or in the header (`Clock (MHz)`), never repeated per cell.
- Fixed decimals per quantity: MHz 0, mV 1 (driver grid 6.25 mV), W 1, °C 0, % 1, GB/s 1, score 0.
- A missing value renders as `—` in `text_faint`, never `0` or blank.
- No more than three sizes per screen, excluding the readouts.

## 6. Spacing, shape and iconography

### 6.1 Grid
The base unit is 4 px (device-independent). Tokens: `xxs 2`, `xs 4`, `sm 8`, `md 12`, `lg 16`, `xl 24`. Panel padding is `sm`, gaps between panels `xs` (1 px border plus a 4 px gutter), form rows `xs`, and label-to-value `md`.

### 6.2 Shape
- Panels are square-cornered rectangles with a 1 px `border`. There is no elevation; panels sit flush on `bg`.
- Inputs and buttons have a 2 px radius. That's the only radius in the system.
- Focus is a 1 px `accent` outline plus a 1 px inset. It's always visible on keyboard focus.
- Row height is 22 px in tables, 24 px for form controls, and 28 px for toolbar buttons.

### 6.3 Glyphs
Icons are drawn in code (QPainter paths, 1.5 px stroke, 12/16 px boxes), so they stay crisp at every DPI and theme. State glyphs use shape as well as color:
- pass: ✓ check
- fail: ✕ cross
- inconclusive: ◇ hollow diamond
- running: ▶ triangle
- pending: ○ hollow circle
- latched e-stop: ■ filled square

There are no pictorial icons in navigation, which is text only.

## 7. Layout

```
┌ Title bar: OC Optimize — <GPU name> — <session provenance> ─────────────────┐
├ Device bar: [GPU ▾] support level · driver · gate · watchdog · e-stop  [SIM]│
├──────────┬──────────────────────────────────────────────────────────────────┤
│ Monitor  │ Page header: title · context actions (right-aligned)            │
│ Curve    ├──────────────────────────────────────────────────────────────────┤
│ Optimize │                                                                  │
│ Stability│   Page body: panels on the 4 px grid                             │
│ Bench    │                                                                  │
│ Profiles │                                                                  │
│ History  │                                                                  │
│ Diagnose │                                                                  │
├──────────┴──────────────────────────────────────────────────────────────────┤
│ Status bar: job state · last sample age · journal path · app CPU / RAM       │
└──────────────────────────────────────────────────────────────────────────────┘
```

- **Navigation rail:** 168 px. Brand header (mark, wordmark, version) on top, then text items in three groups with small non-selectable headers: **Observe** (Monitor, History, Benchmarks), **Tune** (Optimize, Curve, Profiles, Stability), **System** (Diagnostics). The active item gets a rounded `accent_dim` tint and semibold text; there is no side bar (one-sided bars on boxes are banned by the craft floor). Ctrl+1…8 follow this order; each item's tooltip names its shortcut, and a "Shortcuts F1" link at the foot of the rail opens the full list (F1 or Ctrl+/).
- **Device bar:** fixed at 32 px. Its contents follow the order of importance: GPU, support level, then safety state.
- **Fault banner:** a full-width strip under the device bar, `fault_bg` with `fault` text and the ■ glyph. Shown while the e-stop is latched, a job failed, or telemetry is lost. It states what happened, the backend's exact message, and the next step. It can't be dismissed while the condition holds.
- Minimum window size is 1100 × 680 DIP. Below 1280 px wide, side panels collapse under the main chart.

## 8. Components

| Component | Spec |
|---|---|
| **Panel** | Title strip (`section`, `surface_alt`, 24 px) + body on `surface`. Optional right-aligned title actions as flat text buttons |
| **Sheet** | GPU-Z style two-column grid: `text_dim` label, `value` mono right-aligned, unit in `caption`. 22 px rows |
| **Readout** | `caption` label above, `readout` mono value, unit in `caption`, a min/avg/max line in `caption`, and a 1 px trace-colored left rule that ties it to its chart trace |
| **Trace chart** | Rolling time series (60 s / 5 min / 15 min). One y-axis per quantity, at most two per chart (left/right, each colored like its trace). Envelope limits are dashed `trace_limit` lines with an end label. A crosshair on hover shows a value box, and keyboard ← → steps the cursor by one sample |
| **V/F curve chart** | x = voltage (mV), y = clock (MHz). Stock is dashed `trace_stock`; the profile is a solid `trace_clock` line with points. Locked points are hollow squares. The edit cursor is an `accent` crosshair. Points are draggable only in edit mode and snap to the 15 MHz step. A step-limit violation (> 60 MHz between neighbors) draws the segment in `fault` and blocks saving |
| **Badge** | 16 px tall, `caption` text, 1 px outline (dashed for SIM/EMU), 2 px radius |
| **Buttons** | Primary: `accent` fill with `bg` text, at most one per view. Secondary: `surface_alt` fill + `border`. Destructive: secondary style with `fault` text; it always opens a confirmation that names the exact effect |
| **Table** | `QTableView` with 22 px rows, alternating `surface`/`surface_alt`, no vertical gridlines, a sticky header in `caption`, and sorting on every column. The provenance badge is in column 0 |
| **Log console** | Mono `caption`, `surface`, line-colored by level, capped at 5,000 lines |
| **Comparison plot** | Benchmarks. One row per configuration: mean as a dot, run range as a whisker, a dashed vertical baseline line and the delta in %. Dots, not bars: the axis does not start at zero, and a bar would exaggerate a 2 % difference. Fewer than three runs draw a hollow dot labelled "indicative". A configuration with a recorded driver reset is hatched in `fault`, drawn as a cross, labelled "unstable" and ranked last whatever its speed |
| **Chart scales** | Axis floors come from the device (`Session.scales()`): clock from its stock V/F peak, power from its board limit, voltage from its envelope or stock table. Never another card's numbers. The plot area uses the `screen` token, a step darker (dark) or lighter (light) than `surface`. The provenance watermark sits top-left inside the plot, painted over the traces; limit labels move aside instead of overlapping it |
| **Segmented control** | Two or three checkable buttons, `Segment` style, the checked one on `surface_raised` with an `accent` border. Used for Guided / Advanced |
| **Step list** | Guided mode. One `StepRow` per step, separated by 1 px rules. A 24 px number marker: filled `accent` = current, drawn check in `ok` = done, dashed `warn` = blocked, outline = later. The marker is backed by a text tag ("Next step", "Done", "Blocked"), and the current row also gets a `surface_raised` fill with a 1 px `accent` border, so the current action never depends on color alone. Only the current step's button is Primary. A step never enables an action its Advanced equivalent would refuse. Step titles say what is measured, not what is promised: "Test candidate stability", not "Prove a candidate is stable" (a pass is evidence under the tested workloads, not a guarantee) |
| **Run status** | The job console. In Guided mode it sits in a side column and starts collapsed: state chip, Stop, a 6 px progress bar, "Elapsed mm:ss", "Remaining ~mm:ss (estimate)" from the backend budget, and the latest backend line as current activity. "Show output (N lines)" discloses the full log. A failed job opens the log itself so the reason is visible. Advanced mode shows the log expanded under the bounds |
| **Progress** | 6 px flat bar in `accent` with elapsed and estimated remaining time. For any job over 10 s, show the remaining time from the backend `budget` estimate; past the estimate it says so instead of counting negative |
| **Profile standing** | One ranked standing per profile, painted as glyph + word in the table and repeated as a sentence above the detail sheet: Daily candidate, Untested, Draft, Reference only, Invalid, Revoked / Failed validation, Unstable. Unstable (a driver reset in the evidence) and revoked outrank a daily-candidate tier in the file, so they can never read as a recommendation. The detail sheet separates three questions under headings: **Profile file** (schema validity from the backend's `check_profile`), **Hardware** (source GPU UUID, whether the curve applies to this card) and **Stability evidence** (holds, validation, revocations) |
| **Benchmark scope** | Results are compared only inside one scope: GPU, power limit and session, picked in a toolbar. Each scope combo has an "All … (mixed, indicative)" entry that is flagged in the caveat line. A row that did not record a field drops out of a narrowed scope rather than being assumed equal. The clock metric from holds is labelled as clock, never as performance |
| **Chart actions** | Every chart panel's title strip has a "Fit to data" / "Axis from zero" toggle and "Save PNG…". The PNG carries a footer naming the chart, the provenance and the GPU. Trace charts draw a legend (line sample + name, dashed where the trace is dashed); the comparison plot draws a legend for mean, indicative, range, baseline and unstable marks, and rows have tooltips with runs, range and power |
| **Empty states** | Say why it is empty and what fills it ("No trials match these filters (0 of 41). Clear the search box…", "Waiting for the first telemetry sample from the GPU."), in `text_dim`, never `text_faint` |
| **Scroll areas** | `FitScrollArea` pins content width to the viewport, so word-wrapped labels re-wrap instead of running under the vertical scrollbar |

## 9. Interaction

- **Feedback:** every input responds within 100 ms. Anything slower runs off the UI thread, shows progress in the status bar, and keeps the window responsive.
- **Hardware actions** (any backend command that may write) go through a confirmation that lists, in plain language:
  - the exact command;
  - the bounds it is authorized for;
  - the GPU UUID;
  - the provenance it will produce.

  Physical-GPU commands also require ticking "I am at the PC and supervising this run", which maps to the backend's `--supervised` flag. The GUI then starts the backend command. It never calls NVOC directly. The e-stop button is always enabled while a job runs and sends a termination request; the backend watchdog performs the rollback.
- **Guided and Advanced:** Optimize opens in Guided mode (six plain-language steps: check the graphics card, choose a goal, run the safety check, find the card's limits, test candidate stability, use a tested profile). Advanced shows every bound. Both views drive one controller and one console, so the confirmation dialog, supervision flag, gate and rollback are identical. The choice is remembered per data folder (`gui.ini`), not in the registry.
- **Read-only mode:** on an unsupported or unverified GPU, every write-capable control is hidden behind a disabled state with a reason, such as "Writes are disabled: GA102 is not a validated target (read-only support)". Monitoring, curve viewing, history and diagnostics stay fully functional. The Optimize bounds form is disabled too, and the safety-envelope panel says which stops are not characterized for that chip. Profiles and results recorded on a different GPU model are shown dimmed as "reference only" and cannot be exported or validated from that card.
- **Errors:** `show_error` states what failed, why in plain words (`explain(exc)` maps permission, missing-file, locked-journal and bad-JSON cases), and what to do next ("Run Diagnostics → Recover"). The exception's exact text goes behind "Show Details…"; in tables and sheets it goes in the tooltip. Never show a bare "Error", a raw exception string or a stack trace in the main text.
- **Motion:** none, except progress and the live chart scroll. No transitions between pages; the switch is instant.
- **Undo:** curve edits keep an undo stack (Ctrl+Z / Ctrl+Y). Profiles are files and are never overwritten in place; a save creates a new version.

## 10. Accessibility

- Full keyboard operation. Tab order follows reading order. Ctrl+1…8 switch pages. Esc cancels dialogs. F5 refreshes the device. Ctrl+. requests a job stop.
- Every custom widget sets `accessibleName` and `accessibleDescription`. Charts expose their current cursor value and a textual summary (min/avg/max per trace).
- Contrast is AA at minimum for all text, and 3:1 for UI component boundaries and chart traces against `surface`.
- No state is conveyed by color alone; see 3.2 and 6.3. Verified with a deuteranopia simulation in the render review.
- Tested at 100 %, 150 % and 200 % scaling (per-monitor DPI v2, `Qt.HighDpiScaleFactorRoundingPolicy.PassThrough`). All geometry is in device-independent pixels.
- Text expansion: no fixed-width text containers except numeric columns.

## 11. Performance budget

- Idle with a simulated device: < 1 % CPU and < 150 MB RSS.
  Measured 2026-12-07 (offscreen, 60 s windows): idle 0.16–0.31 % of one core, live Monitor 2.6 %, minimized 0.03 %; 89–93 MB working set.
- Telemetry polls at 2 Hz on a worker thread. Charts repaint only when new data arrives or the window is visible, and pause while minimized.
- History tables load lazily (paged `QAbstractTableModel`). The journal is opened read-only.
- No timers run on hidden pages.
