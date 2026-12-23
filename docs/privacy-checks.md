# Privacy and secret checks

OC Optimize is a public repository built on a personal gaming PC, so every commit,
release bundle and source zip is checked for secrets and personal data.

## What runs where

| Where | What |
|---|---|
| Pre-commit hook (`.githooks/pre-commit`) | Gitleaks on staged changes; `tools/privacy_check.py --staged` |
| CI workflow `privacy.yml` (every branch and tag push, every pull request) | Gitleaks over all refs; `privacy_check.py --range=--all`; its unit tests |
| CI `release` job, before anything is uploaded | `privacy_check.py --archive` on the Windows bundle (including the PyInstaller PYZ inside `oc-optimize.exe`) and on the source zip; Gitleaks over the extracted bundle |

Enable the hook once per clone:

```powershell
git config core.hooksPath .githooks
winget install Gitleaks.Gitleaks
```

## What `privacy_check.py` blocks

- Commit, committer and tagger emails that are not GitHub no-reply addresses
  (set yours with `git config user.email <id>+<login>@users.noreply.github.com`).
- Home-folder paths that reveal an account name (`C:\Users\<name>\…`, `/home/<name>/…`).
  Use `%USERPROFILE%` or a placeholder instead.
- Real NVIDIA GPU UUIDs. Test fixtures must use patterned placeholders such as
  `GPU-12345678-abcd-1234-abcd-1234567890ab`, which the check recognises as synthetic.
- MAC addresses, Windows SIDs, personal webmail or school email addresses, private-key headers
  and common token prefixes.
- Local data files: databases and journals, crash dumps, logs, `.env`, key stores, HAR files,
  `.claude/settings.local.json`.
- Images carrying EXIF, XMP or PNG text metadata.

Findings are printed masked. For a reviewed, harmless value (for example an author credit inside
a third-party licence), add its hash to `.privacy-allowlist`:

```powershell
python tools/privacy_check.py --hash "<value>" >> .privacy-allowlist
```

Gitleaks false positives are allowlisted narrowly in `.gitleaks.toml`: path and line shape must
both match.

## Source zips

`.gitattributes` marks agent working notes (`HANDOFF_*.md`), `.claude/`, `.github/` and
`.githooks/` as `export-ignore`, so release source zips contain only the application, tests,
docs and build scripts.
