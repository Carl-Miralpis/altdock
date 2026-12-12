# Security policy

altdock stores Roblox session cookies, so security reports are taken seriously.

## Reporting a vulnerability

Please **do not open a public issue** for a security problem.

Use GitHub's private reporting instead: open the **Security** tab of this repository and choose
**Report a vulnerability**. Include what you found, the steps to reproduce it, and the altdock
version (the output of `python -m altdock doctor`, or the name of the release you downloaded).

Never include real cookies, passwords or login tickets in a report. Redact them first.

You can expect a first reply within a few days. Fixes ship in a new release and are noted in the
[changelog](CHANGELOG.md).

## Supported versions

Only the latest release receives security fixes.

## Scope

What altdock protects, and what it deliberately does not, is written down in
[docs/THREAT_MODEL.md](docs/THREAT_MODEL.md).
