# Contributing to altdock

Thanks for helping. altdock is a small Windows app with a strict security stance, so a few rules
keep it that way.

## Set up

Requires Windows, Python 3.12+ and Microsoft Edge or Google Chrome.

```bash
python -m venv .venv
.venv\Scripts\activate
python -m pip install -e ".[dev]"
```

## Check your change

Double-click `check.bat` (or `check-full.bat` for every test), or run:

```bash
ruff format . && ruff check . && mypy && pytest
```

CI runs the same checks on Windows and Linux. A pull request needs a green CI run.

## Rules that are tested

- **No runtime dependencies.** altdock uses the Python standard library only. Dev tools are fine.
- **No new network destinations.** altdock only talks to a short allow-list of Roblox endpoints
  (`tests/test_no_network.py`).
- **Secrets never reach logs, errors or disk in plain text.** Wrap them in the secret type and use
  the redaction helpers (`src/altdock/security/`).
- **Add a test** for every bug fix and every new behaviour.

## Pull requests

1. Fork the repo and create a branch from `main`.
2. Keep each pull request to one change, and describe what and why.
3. Add a line to the `Unreleased` section of [CHANGELOG.md](CHANGELOG.md).
4. Never include real accounts, cookies, tickets or webhook URLs in code, tests or screenshots.

## Commit messages

Start with a verb and say what changed, for example `Fix rejoin after a failed teleport`.

## Releasing (maintainers)

1. Update `version` in `pyproject.toml` and `__version__` in `src/altdock/__init__.py`, then move the
   `Unreleased` notes under the new version in `CHANGELOG.md`.
2. Build the installer: `powershell -ExecutionPolicy Bypass -File packaging\build.ps1`. It runs the
   smoke tests and writes `release\altdock-X.Y.Z-setup.exe` and its `.sha256` file.
3. Commit, then tag and push: `git tag vX.Y.Z && git push origin vX.Y.Z`.
4. On GitHub, draft a release for the tag and attach the installer and its checksum.
