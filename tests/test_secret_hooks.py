"""The local secret scan hooks (scripts/hooks/), offline.

gitleaks itself is replaced by a stub that fails when a file named marker.txt is
in what it was asked to scan, so these tests check what the hooks hand to the
scanner (staged changes, the right commit range) and that installing them leaves
a clone's own hooks alone. No network and no real keys.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parents[1] / "scripts" / "hooks"

STUB = """#!/usr/bin/env bash
# Stand-in for gitleaks: "finds a leak" when marker.txt is in the scanned set.
opts=
staged=
for arg in "$@"; do
  case "$arg" in
    --log-opts=*) opts=${arg#--log-opts=} ;;
    --staged) staged=1 ;;
  esac
done
if [ -n "$staged" ]; then
  files=$(git diff --cached --name-only)
else
  # shellcheck disable=SC2086
  files=$(git log --format= --name-only $opts)
fi
if printf '%s\\n' "$files" | grep -qx marker.txt; then exit 1; fi
exit 0
"""

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    return subprocess.run(["git", *args], cwd=cwd, env=env, text=True, capture_output=True, check=check)


def commit_file(repo: Path, name: str, *, verify: bool = True) -> subprocess.CompletedProcess[str]:
    (repo / name).write_text("x\n")
    git(repo, "add", name)
    extra = [] if verify else ["--no-verify"]
    return git(repo, "commit", "-q", "-m", name, *extra, check=False)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A clone with the hook scripts in it, a stub scanner, and two bare remotes."""
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copytree(HOOKS, repo / "scripts" / "hooks")
    tools = repo / ".tools" / "bin"
    tools.mkdir(parents=True)
    (tools / "gitleaks").write_text(STUB)
    (tools / "gitleaks").chmod(0o755)
    (repo / ".gitignore").write_text(".tools/\n")
    git(tmp_path, "init", "-q", "-b", "main", str(repo))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    for name in ("public", "backup"):
        git(tmp_path, "init", "-q", "--bare", f"{name}.git")
        git(repo, "remote", "add", name, str(tmp_path / f"{name}.git"))
    git(repo, "push", "-q", "public", "main")
    git(repo, "fetch", "-q", "public")
    return repo


def install(repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(repo / "scripts" / "hooks" / "install.sh")],
        text=True,
        capture_output=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull},
    )


def test_install_keeps_an_existing_hook_and_changes_no_setting(repo: Path) -> None:
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    ran = repo / ".git" / "commit-msg-ran"
    (hooks / "commit-msg").write_text(f"#!/bin/sh\ntouch '{ran}'\n")
    (hooks / "commit-msg").chmod(0o755)

    assert install(repo).returncode == 0
    assert install(repo).returncode == 0  # safe to run again

    assert git(repo, "config", "--get", "core.hooksPath", check=False).stdout == ""
    assert commit_file(repo, "ok.txt").returncode == 0
    assert ran.exists(), "the clone's own commit-msg hook no longer runs"


def test_install_stops_at_someone_elses_pre_commit(repo: Path) -> None:
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    theirs = "#!/bin/sh\nexit 0\n"
    (hooks / "pre-commit").write_text(theirs)
    (hooks / "pre-commit").chmod(0o755)

    result = install(repo)

    assert result.returncode == 1
    assert "scan-secrets.sh" in result.stderr  # says what to add
    assert (hooks / "pre-commit").read_text() == theirs
    assert not (hooks / "pre-push").exists()  # nothing half-installed


def test_install_leaves_a_custom_hooks_path_alone(repo: Path, tmp_path: Path) -> None:
    """A custom path may be shared with other projects or differ per worktree."""
    for value in (str(tmp_path / "team-hooks"), ".githooks"):
        git(repo, "config", "core.hooksPath", value)

        result = install(repo)

        assert result.returncode == 1
        assert "NOT on" in result.stderr and "scan-secrets.sh" in result.stderr
        assert not (tmp_path / "team-hooks").exists()
        assert not (repo / ".githooks").exists()
        assert not (repo / ".git" / "hooks" / "pre-commit").exists()


def test_install_leaves_a_hooks_path_from_the_users_config_alone(repo: Path, tmp_path: Path) -> None:
    shared = tmp_path / "shared-hooks"
    shared.mkdir()
    global_config = tmp_path / "gitconfig"
    global_config.write_text(f"[core]\n\thooksPath = {shared}\n")

    result = subprocess.run(
        [str(repo / "scripts" / "hooks" / "install.sh")],
        text=True,
        capture_output=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": str(global_config), "GIT_CONFIG_SYSTEM": os.devnull},
    )

    assert result.returncode == 1
    assert list(shared.iterdir()) == []  # other projects' git is untouched


def test_a_linked_worktree_is_scanned_too(repo: Path, tmp_path: Path) -> None:
    assert install(repo).returncode == 0
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", "-b", "topic", str(linked))

    assert commit_file(linked, "ok.txt").returncode == 0
    blocked = commit_file(linked, "marker.txt")
    assert blocked.returncode == 1 and "BLOCKED" in blocked.stderr
    commit_file(linked, "marker.txt", verify=False)
    assert git(linked, "push", "-q", "public", "topic", check=False).returncode == 1

    # Installing again from inside the linked worktree writes to the same place.
    again = subprocess.run(
        [str(linked / "scripts" / "hooks" / "install.sh")],
        text=True,
        capture_output=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull},
    )
    assert again.returncode == 0
    assert not (linked / ".git" / "hooks").exists()


def test_commit_is_blocked_when_the_staged_change_has_a_leak(repo: Path) -> None:
    install(repo)
    assert commit_file(repo, "ok.txt").returncode == 0
    blocked = commit_file(repo, "marker.txt")
    assert blocked.returncode == 1
    assert "BLOCKED" in blocked.stderr


def test_commit_is_blocked_when_the_scanner_is_missing(repo: Path) -> None:
    install(repo)
    (repo / ".tools" / "bin" / "gitleaks").unlink()
    env_path = os.pathsep.join(p for p in os.environ["PATH"].split(os.pathsep) if not (Path(p) / "gitleaks").exists())
    (repo / "ok.txt").write_text("x\n")
    git(repo, "add", "ok.txt")
    result = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "ok"],
        cwd=repo,
        text=True,
        capture_output=True,
        env={**os.environ, "PATH": env_path},
    )
    assert result.returncode == 1
    assert "make tools" in result.stderr


def test_push_scans_commits_made_past_the_commit_hook(repo: Path) -> None:
    install(repo)
    git(repo, "switch", "-q", "-c", "topic")
    commit_file(repo, "marker.txt", verify=False)
    assert git(repo, "push", "-q", "public", "topic", check=False).returncode == 1

    # An existing branch too: the range is what the remote lacks.
    git(repo, "switch", "-q", "main")
    commit_file(repo, "ok.txt")
    assert git(repo, "push", "-q", "public", "main", check=False).returncode == 0
    commit_file(repo, "marker.txt", verify=False)
    assert git(repo, "push", "-q", "public", "main", check=False).returncode == 1


def test_push_scans_commits_that_only_another_remote_has(repo: Path, tmp_path: Path) -> None:
    """A commit already on a private backup has still never been public."""
    install(repo)
    git(repo, "switch", "-q", "-c", "topic")
    commit_file(repo, "marker.txt", verify=False)
    git(repo, "push", "-q", "--no-verify", "backup", "topic")
    git(repo, "fetch", "-q", "backup")

    by_name = git(repo, "push", "-q", "public", "topic", check=False)
    by_url = git(repo, "push", "-q", str(tmp_path / "public.git"), "topic", check=False)

    assert by_name.returncode == 1 and "BLOCKED" in by_name.stderr
    assert by_url.returncode == 1 and "BLOCKED" in by_url.stderr


def test_clean_new_branch_pushes(repo: Path, tmp_path: Path) -> None:
    install(repo)
    git(repo, "switch", "-q", "-c", "topic")
    commit_file(repo, "ok.txt")
    assert git(repo, "push", "-q", "public", "topic", check=False).returncode == 0
    assert git(repo, "push", "-q", str(tmp_path / "public.git"), "topic:other", check=False).returncode == 0
