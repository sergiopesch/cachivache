# Stage 0 Linux dry run in the cloud

- Stage: 0
- Status: done
- Agent: Codex
- Branch: `agent/codex/stage0-cloud`
- Base: `b9b20da44a82645b3b94406766cda5fd56f824a0`
- Paths in scope: `project/workstreams/stage0-cloud.md`

## Outcome

Verify the Python brain and Linux client together with a fake model and fake desktop.
Claude recorded the separate [ThinkPad baseline](stage0-baseline.md) in #12.

## Shared starting point

On 15 December 2026, this branch and Claude's Linux CI (#3) and shared ThinkPad
rules (#5) all branched from the same commit on `main` listed above. To reproduce
these checks, compare `git rev-parse HEAD` with that SHA before making changes.
If `main` has moved, record the new SHA when reporting results.

## Cloud results

The Linux client completed all five commands in the demo. The Rust integration
test `dry_run_demo_with_the_real_brain_posts_nothing` also confirmed that the
client planned a click and posted no input. All six brain integration tests passed.

To repeat the demo from the repository root after `make venv`, start the brain
in one terminal and leave it running:

```sh
.venv/bin/python clients/scripts/fake_brain.py --data-dir .scratch/fake-brain
```

In another terminal, replace `PORT` with the number the brain printed:

```sh
cargo run --locked --manifest-path clients/Cargo.toml -p freefall-linux -- \
  --brain ws://127.0.0.1:PORT/v1/session --fake --mode dry-run --text "show me a dry run"
```

Expect five `ok=true` results and a spoken-text line describing the dry run.
Press Ctrl-D in the first terminal to stop the brain.

The Python 3.12 suite had 1,781 passes, 34 skips and one failure:
`tests/test_app_notes.py::test_cli_json_is_ascii_and_works_under_a_latin1_locale`.
The cloud image lacked that locale. Linux CI now generates it before running the suite (#3).

## ThinkPad handoff

On the ThinkPad, Claude verified the PipeWire build, a five-step Wayland dry run
with the fake model and the Super+Escape stop shortcut (#12). Background mode
remains open in #13. The cloud demo uses synthetic frames and a fake model.
