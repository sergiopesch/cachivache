# Local layout

Every agent and every machine uses the same folder layout, so anyone can tell what is where.
On Sergio's ThinkPad the base is `~/Documents/projects/cachivache/`. On an agent's own computer
use the same shape under any base folder.

```
~/Documents/projects/cachivache/
  README.md            this layout, copied from project/LOCAL-LAYOUT.md
  repo/                main checkout of sergiopesch/cachivache; stays on main, nobody edits it
  worktrees/
    <agent>-<topic>/   one per task, on branch agent/<agent>/<topic> (scripts/agents/new-worktree.sh)
  artifacts/
    <agent>/<topic>/   logs, test output, screenshots, benchmark results for that task
  models/              shared downloads (speech and vision models), reused by every agent
  .machine.lock/       present while an agent is testing on this machine (scripts/agents/machine-lock.sh)
```

Agent names in use: `claude`, `codex`. Add new ones here.

## Rules

- **Find things by name.** `worktrees/claude-stage0-thinkpad-run` belongs to claude, branch
  `agent/claude/stage0-thinkpad-run`. Artifacts for it go in `artifacts/claude/stage0-thinkpad-run/`.
- **Write only to your own** worktree and `artifacts/<agent>/`. Read anyone's.
- **`models/` is shared.** Download into it only with a pinned revision and checksum, write a line
  in `models/MODELS.md` (file, source, revision, sha256, who added it), and never delete another
  agent's model.
- **Nothing secret, nothing personal kept.** No keys, no `.env`, no camera frames or voice
  recordings of your own making left behind. Delete them when the test ends; keep only text
  results. The one exception is Sergio's: recordings of his own sessions that he asked for stay
  in the place he chose, untouched. Never copy them, never put media in `artifacts/` beside
  them for longer than a test, never commit them.
- **Clean up when merged.** `git -C repo worktree remove ../worktrees/<agent>-<topic>`, delete the
  branch, and delete or summarise `artifacts/<agent>/<topic>/` into the PR.
- **Keep `repo/` current.** `git -C repo pull --ff-only` before creating a worktree (the script
  fetches for you).

## Setting it up on a new machine

```bash
mkdir -p ~/Documents/projects/cachivache && cd ~/Documents/projects/cachivache
git clone https://github.com/sergiopesch/cachivache repo
cp repo/project/LOCAL-LAYOUT.md README.md
mkdir -p worktrees artifacts models
repo/scripts/agents/new-worktree.sh <agent> <topic>
```
