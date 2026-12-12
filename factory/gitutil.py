from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

EXCLUDES = [":(exclude)**/__pycache__/**", ":(exclude)*.pyc", ":(exclude)node_modules/**",
            ":(exclude).pytest_cache/**"]

GITIGNORE = "__pycache__/\n*.pyc\n.pytest_cache/\nnode_modules/\n.venv/\n.env\n"


def git(repo, *args, check=True) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout


def head_commit(repo) -> str:
    return git(repo, "rev-parse", "HEAD").strip()


def ls_files(repo) -> list[str]:
    out = git(repo, "ls-files", "-z")
    return [f for f in out.split("\0") if f]


def all_files(repo) -> list[str]:
    """Tracked + untracked-but-not-ignored files."""
    out = git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    return [f for f in out.split("\0") if f]


def add_intent(repo) -> None:
    """Make untracked (new) files visible to `git diff`."""
    git(repo, "add", "-N", "--", ".", *EXCLUDES, check=False)


def diff(repo, base: str, exclude=()) -> str:
    add_intent(repo)
    extra = [f":(exclude){e}" for e in exclude]
    return git(repo, "diff", base, "--", ".", *EXCLUDES, *extra, check=False)


def numstat(repo, base: str) -> dict[str, tuple[int, int]]:
    add_intent(repo)
    out = git(repo, "diff", "--numstat", base, "--", ".", *EXCLUDES, check=False)
    res = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            a, d, path = parts
            res[path] = (int(a) if a.isdigit() else 0, int(d) if d.isdigit() else 0)
    return res


def _identity(repo):
    git(repo, "config", "user.email", "factory@local", check=False)
    git(repo, "config", "user.name", "factory", check=False)


def prepare_workcopy(src: str | Path, dest: str | Path) -> Path:
    """Copy `src` into `dest` as a fresh git repo with one commit, so the agents
    never touch the user's checkout. Git repos are cloned from HEAD (tracked
    state); plain folders are copied."""
    src, dest = Path(src).resolve(), Path(dest).resolve()
    if dest.exists():
        shutil.rmtree(dest)
    if (src / ".git").exists():
        subprocess.run(["git", "clone", "-q", "--local", str(src), str(dest)], check=True)
        _identity(dest)
        if not (dest / ".gitignore").exists():
            (dest / ".gitignore").write_text(GITIGNORE)
            git(dest, "add", ".gitignore")
            git(dest, "commit", "-qm", "factory: add .gitignore")
        return dest
    skip = shutil.ignore_patterns(".git", ".venv", "venv", "node_modules", "__pycache__", ".env",
                                  "*.pyc", ".pytest_cache")
    shutil.copytree(src if src.exists() else _mk(src), dest, ignore=skip)
    git(dest, "init", "-q")
    _identity(dest)
    if not (dest / ".gitignore").exists():
        (dest / ".gitignore").write_text(GITIGNORE)
    if not any(p for p in dest.iterdir() if p.name not in (".git", ".gitignore")):
        (dest / "README.md").write_text("# project\n")
    git(dest, "add", "-A")
    git(dest, "commit", "-qm", "factory: baseline")
    return dest


def _mk(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    return p


def kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        proc.kill()
