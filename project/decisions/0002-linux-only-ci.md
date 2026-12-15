# 0002. CI runs on Linux only

- Status: accepted (Sergio, 2026-12-15: "this should be just for linux")
- Date: 2026-12-15

## Context

Upstream's workflows run Python and Rust tests on macOS and Windows runners, build and test the
Swift app on macOS, build an MSI on Windows, scan Swift with CodeQL on macOS, publish macOS and
Windows releases, and run OpenSSF Scorecard. On a private repository macOS and Windows minutes are
billed at a multiple of Linux minutes, and Scorecard only works on public repositories.

## Decision

- `ci.yml`: keep the Linux jobs (lint, schema, python-ubuntu, rust-ubuntu, linux-e2e, gitleaks,
  audit, workflows, leak-scan). Remove the macOS and Windows matrix entries and the swift, install
  and msi jobs. The Windows clippy cross-check stays: it runs on the Linux runner.
- Delete `release.yml` (macOS/Windows release pipeline) and `scorecard.yml` (public repos only).
- Delete `codeql.yml` and the `dependency-review` job: on a private personal repo both need GitHub
  Advanced Security (code scanning and the dependency review API returned "not enabled" /
  "Forbidden" on the first run). The `audit` job (pip-audit on every pin, cargo-deny for
  advisories and licences) still covers known-vulnerable and badly licensed dependencies.
  Restore both if the repo goes public or gets Advanced Security.
- `make ci` itself is unchanged; `ci-swift` already skips on Linux.

## Consequences

- Upstream merges will conflict in these workflow files. Resolve by keeping our Linux-only
  versions and taking upstream's changes to the Linux jobs.
- A Linux release workflow (AppImage) gets its own ADR when we ship one.
