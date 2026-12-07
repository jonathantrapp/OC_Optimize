# Project-scoped Claude Code skills

Vendored copies, pinned to the commits that were reviewed before install.

| Skill | Source | Commit | License |
|---|---|---|---|
| `impeccable` (+ `agents/impeccable-*.md`) | https://github.com/pbakaus/impeccable (`.claude/skills/impeccable`) | d3c30a3 | Apache-2.0 |
| `ui-ux-pro-max` | https://github.com/nextlevelbuilder/ui-ux-pro-max-skill (`.claude/skills/ui-ux-pro-max`) | ad81b31 | MIT |

Review notes (2026-12-07):

- `ui-ux-pro-max`: local CSV search scripts (`scripts/search.py`), stdlib only,
  no network, no subprocesses, no hooks.
- `impeccable`: skill text, references and a launcher (`scripts/impeccable`,
  `impeccable.cmd`) that runs a prebuilt engine binary, downloaded on first use
  from the project's GitHub releases and checked against
  `scripts/engine-checksums.txt`. The upstream install also adds
  SessionStart / PostToolUse(Edit|Write) / Stop hooks that run that engine on
  every edit and at the end of every turn. **Those hooks are deliberately not
  installed here**: the detectors target HTML/CSS (this project's UI is
  PySide6), and they would add a binary run to every edit. Add them from
  upstream `.claude/settings.json` if wanted.

Update: re-clone upstream, review the diff, copy the same folders, bump the
commit column.
