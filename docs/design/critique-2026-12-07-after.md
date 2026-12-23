# Design re-critique, 2026-12-07 (after the implementation pass)

Same method and rubric as `critique-2026-12-07.md`: Impeccable `critique`, Assessment A (design review of
offscreen renders; the web detector does not apply to Qt Widgets), scored on Nielsen's ten heuristics, 0–4 each.

Evidence set:
- Final renders: `D:\OC-work\gui-after2\final` (dark) and `final-light`, RTX 3070 FE simulated, 1360×820.
- Matrix: `D:\OC-work\gui-after2\matrix`, 16 configurations × 9 views. 3070 (writable) and 4070 (read-only),
  dark and light, 1360×820 at 100/150/200 % plus 1100×680 (the minimum window) at 100 %. All renders completed
  with empty stderr.
- Before/after pairs, all eight pages plus Guided and Advanced Optimize, dark and light:
  `D:\OC-work\gui-after2\compare` (before = commit f8c5242, called 6b988c5 before the 2026-12-07 history rewrite, so the image labels still say 6b988c5; rendered from a `git archive` export).
- Tests: 213 GUI + backend tests pass (`python -m unittest discover -s tests`, 783 s).

Score: **33/40 (Good)**, up from 23/40.

| Heuristic | Before | After | Evidence |
|---|---|---|---|
| Visibility of system status | 3 | 4 | The Guided run-status column shows the state chip, elapsed time, estimated remaining time (from the backend budget) and the current backend line. "N of 6 done" sits in the step panel title. The device bar shows gate, e-stop and job state on every page |
| Match with the real world | 2 | 3 | Step titles use plain words ("Find your card's limits", "Test candidate stability"). Raw enums are gone from History and Profiles ("Measured on a physical GPU"). Benchmarks label the clock metric as a clock, not performance. Still technical: the Advanced bounds form and backend log, by design |
| User control and freedom | 3 | 3 | Stop on every job, the output disclosure can be collapsed or expanded, and Guided/Advanced are switchable at any time with the same controller. No undo for runs (they are hardware jobs; rollback is the backend's) |
| Consistency and standards | 2 | 3 | One chart-actions pattern on every chart (fit/zero toggle and Save PNG…), one error dialog (`show_error`) and one standing vocabulary across Profiles, Curve and Benchmarks. Remaining: Sheet rows without units align values differently from rows with units (Stability "Driver resets") |
| Error prevention | 2 | 4 | Unstable and revoked profiles outrank a daily-candidate tier and are never preselected (the Curve default skips them). Benchmarks compare only inside one GPU/limit/session scope, and a row with a missing field drops out of a narrowed scope. A read-only GPU blocks step 1 with its reason, and every later step is disabled |
| Recognition rather than recall | 3 | 4 | The current step has three cues: filled number, "Next step" tag, and a raised, outlined row. Only its button is Primary. "Next: Run the safety check." repeats in the run-status column. Charts have legends |
| Flexibility and efficiency | 2 | 3 | Ctrl+1…8 and the F1 shortcuts list, Advanced for experts, chart PNG export with a provenance footer, sortable standings. No trace toggling on charts yet |
| Aesthetic and minimalist design | 3 | 3 | Dark stays dense and restrained. The idle console no longer takes half of Guided mode. Light is now a flat paper scheme (white surfaces, hairline borders) instead of grey 3D slabs. The Benchmarks caveat paragraph is still long |
| Error recovery | 2 | 3 | Errors say what failed, why in plain words, and what to do next; the exact text sits behind Show Details or in a tooltip. A failed job opens its own output. The failure reasons in Profiles, History and Benchmarks use `fault`/`text` colors, not faint text |
| Help and documentation | 1 | 3 | Every Guided step explains what it does and its duration (backend estimate). Empty states teach ("No trials match these filters… Clear the search box"). The read-only reason names the board and the missing measurement |

## Finding status

| ID | Finding | Status | Evidence |
|---|---|---|---|
| F1 | Unclassified failed holds | fixed (earlier) | Profiles: "Driver reset in 1 of 3 holds" in `fault` |
| F2 | Failed configs ranked first | fixed (earlier) | Benchmarks: m30 hatched, ranked last |
| F3 | Unstable profile in Curve compare | fixed | Tagged "· unstable", and the default now skips unstable profiles (before this pass it fell back to the newest one, which was unstable) |
| F4 | Provenance tiers not distinct | partly | Badges and the dashed SIM watermark are consistent; the VALID seal still uses a text check |
| F5 | 3070 axis floors on every card | fixed | 4070 Monitor: clock axis to 2500, power stop 200 W |
| F6 | Other GPUs' data shown as own | fixed | Profiles: "Source GPU: Another card · GPU-xxxxxxxx…"; Benchmarks GPU scope |
| F7 | Mixed workloads | fixed (earlier) | Workload labels; unlabelled group warned in caveat |
| F8 | Truncated bar baseline | fixed | Dots, not bars; "axis fitted to data" stated under the axis; "Axis from zero" toggle |
| F9 | No beginner path | fixed | Guided mode, six steps |
| F10 | Watermark under traces | fixed | Top-left, painted over traces with a `screen` fill |
| F11 | Stop-line labels collide | fixed | Single end label ("200 W stop"), placed clear of the legend |
| F12 | Disabled Stop still red | fixed | Disabled Stop is neutral grey |
| F13 | Power readout always amber | fixed | Readout colors only on warn/fault state |
| F14 | Envelope "—" without reason | fixed | "Not characterized for AD104: a dash means…" |
| F15 | Form editable on read-only GPU | fixed | 4070 Guided: goal combo and all steps disabled |
| F16 | "≥ 2000 MHz" hard-coded | fixed | 4070 shows "≥ 2400 MHz" |
| F17 | Raw enums | fixed | "Measured on a physical GPU"; enum in tooltip |
| F18 | Profiles Cap/name elided | fixed | Full names (hybrid-1050mV-m30lo-m45hi); Cap "2070 @ 1050" |
| F19 | Checkbox without check | fixed | Drawn check |
| F20 | No primary action | fixed | One Primary per view (current step / Run) |
| F21 | History filters blank | fixed | "All" |
| F22 | Faint failure reasons | fixed | Reasons in `fault`/`text`; empty-chart text in `text_dim`; History fault wraps |
| F23 | Raw exception strings | fixed | `show_error` / `explain()`; exact text in Show Details or tooltip (curve, benchmarks, diagnostics, history, jobs, optimize, stability) |
| F24 | Shortcuts undiscoverable | fixed | "Shortcuts F1" in the rail, tooltips name Ctrl+N |
| F25 | Charts can't fit/zero/export | mostly fixed | Fit/zero toggle, Save PNG with footer, legends, row tooltips. Trace toggling not implemented |
| F26 | No icon or mark | fixed | Brand mark; 10-size ICO (16–256 px) |
| F27 | Empty states don't teach | fixed | Monitor, History, Stability, Benchmarks, Diagnostics events, Checks |
| F28 | Benchmarks dead space | fixed | Chart height follows row count; table takes the rest |
| F29 | Trace antialiasing off | fixed | Antialiased traces in every chart |
| F30 | Mixed dash glyphs | fixed | Em dash "—" for empty values throughout |
| F31 | Folder footer wraps mid-path | fixed | One path per line |
| F32 | Full-width Diagnostics buttons | fixed | `CheckRows`: name + purpose, last result, button at natural width |

## New findings from this pass

| ID | P | Finding | Status |
|---|---|---|---|
| N1 | P1 | Mixed hold results (2 of 6 passed, 3 envelope stops) painted green | fixed: green only when every hold passed, otherwise `warn` |
| N2 | P2 | Comparison chart always elided the longest configuration name (label column 4 px short) | fixed |
| N3 | P2 | Driver-reset notes in Benchmarks used `warn` like envelope stops | fixed: crash → `fault` |
| N4 | P3 | Sheet rows without a unit left-align their value next to right-aligned numeric rows (Stability "Driver resets") | open |
| N5 | P3 | Benchmarks caveat is a long paragraph | open |
