# 0001. Fork Freefall instead of starting from scratch

- Status: accepted
- Date: 2026-12-15

## Context

Freefall (MIT) already has a model-agnostic Python brain, a safety gate, a tested protocol and a
Rust Linux client for X11 and Wayland. It lacks push to talk, a tray UI, app launching and system
tools on Linux, and its Wayland path has never run on a real desktop.

## Decision

Import Freefall with its full history, keep `upstream` as a remote, and build our Linux features
on top. Keep our code in new modules where possible and leave `app/`, `clients/windows/` and
`docs/` untouched so upstream merges stay cheap.

## Consequences

- We inherit upstream's quality bar (`make ci`, pinned dependencies, offline tests).
- The MIT notice in `LICENSE` must stay. Our own additions are under the same licence unless we
  decide otherwise in a later ADR.
- Upstream CI includes macOS and Windows jobs, which cost more Actions minutes on a private repo.
