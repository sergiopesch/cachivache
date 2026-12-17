# Review instructions

Failure in this repo means cachivache acts on Sergio's computer or accounts in a way he did
not ask for: something bought, sent or deleted without his yes, a secret or password field
read or logged, his voice or camera frames leaving the machine where the UI does not say so,
or his appearance altered in a render. That is always Important.

- A claim about behaviour needs a file and a line as evidence.
- If a bug is part of a pattern, say so, so every case gets fixed.
- When the safety gate, instant commands or anything that starts work before he finishes
  speaking changes, check that nothing is acted on or shown for words he took back.
- When a hot path changes (capture, speech, planning, model calls, cards), the PR needs
  before and after median and p95 with the command used. A speed claim without them is
  Important.
- Tests that reach the network, real input or a real key are Important: tests stay offline.
- Changes under `app/`, `clients/windows/` or `docs/` outside an upstream sync are Important:
  those are upstream's, and edits there make every later sync harder.
- Skip lockfiles, generated code, and anything CI already checks (formatting, lint, pins,
  workflow policy, secrets in history).
- On a re-review, look only at what changed since the last one.
- Style and naming are a Nit. Report five of those at most.
