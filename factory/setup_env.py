"""Install dependencies and find project rules, so the factory works on an unseen repo.
Detection is by files; FACTORY_INSTALL_CMD / FACTORY_PRE_TEST_CMD override it."""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .gitutil import kill_tree


def detect_install(repo) -> str:
    if os.getenv("FACTORY_INSTALL_CMD"):
        return os.environ["FACTORY_INSTALL_CMD"]
    r = Path(repo)
    if (r / "pnpm-lock.yaml").exists() or (r / "pnpm-workspace.yaml").exists():
        return "pnpm install --frozen-lockfile" if (r / "pnpm-lock.yaml").exists() else "pnpm install"
    if (r / "package-lock.json").exists():
        return "npm ci"
    if (r / "yarn.lock").exists():
        return "yarn install --frozen-lockfile"
    if (r / "package.json").exists():
        return "npm install"
    if (r / "requirements.txt").exists():
        return f'"{sys.executable}" -m pip install -q -r requirements.txt'
    return ""


def run_shell(cmd: str, cwd, timeout: int = 900) -> tuple[int | None, str]:
    full = f'cmd.exe /s /c "{cmd}"' if os.name == "nt" else cmd
    try:
        p = subprocess.Popen(full, shell=os.name != "nt", cwd=str(cwd), stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    except OSError as e:
        return None, str(e)
    try:
        out, _ = p.communicate(timeout=timeout)
        return p.returncode, out[-3000:]
    except subprocess.TimeoutExpired:
        kill_tree(p)
        return None, f"timed out after {timeout}s"


def install(repo, run_dir=None) -> dict:
    """Never raises. Returns {cmd, rc, output}; a failed install shows up later as a BLOCKED baseline."""
    cmd = detect_install(repo)
    if not cmd:
        return {"cmd": "", "rc": 0, "output": ""}
    rc, out = run_shell(cmd, repo)
    res = {"cmd": cmd, "rc": rc, "output": out}
    if run_dir:
        try:
            (Path(run_dir) / "install.log").write_text(f"$ {cmd}\nrc={rc}\n{out}", encoding="utf-8")
        except OSError:
            pass
    return res


def pre_test(repo) -> dict:
    """Optional: e.g. `docker compose up -d && pnpm db:reset` so API tests have a database."""
    cmd = os.getenv("FACTORY_PRE_TEST_CMD", "")
    if not cmd:
        return {"cmd": "", "rc": 0}
    rc, out = run_shell(cmd, repo)
    return {"cmd": cmd, "rc": rc, "output": out}


def find_project_rules(repo, limit: int = 8000) -> str:
    """UI-library agent rules that ship inside installed packages
    (node_modules/@scope/pkg/agents/llms.txt), plus AGENTS.md / CLAUDE.md-style files in the repo."""
    parts = []
    repo = Path(repo)
    for pat in ("node_modules/@*/*/agents/llms.txt", "node_modules/*/agents/llms.txt"):
        for f in sorted(glob.glob(str(repo / pat)))[:2]:
            try:
                parts.append(f"## {Path(f).relative_to(repo).as_posix()}\n" + Path(f).read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
    for name in ("AGENTS.md", "CONTRIBUTING.md"):
        if (repo / name).is_file():
            parts.append(f"## {name}\n" + (repo / name).read_text(encoding="utf-8", errors="replace")[:3000])
    return "\n\n".join(parts)[:limit]


def docker_available() -> bool:
    return shutil.which("docker") is not None
