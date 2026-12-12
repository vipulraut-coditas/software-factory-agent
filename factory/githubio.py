"""GitHub I/O with plain git + the REST API. The token is passed per command via an
HTTP header, so it is never stored in .git/config, a remote URL, or a log."""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import urllib.request
from pathlib import Path

from . import gitutil

BOT_NAME = os.getenv("FACTORY_GIT_NAME", "factory-bot")
BOT_EMAIL = os.getenv("FACTORY_GIT_EMAIL", "factory-bot@users.noreply.github.com")


def parse_slug(url: str) -> str:
    """https://github.com/o/r(.git) | git@github.com:o/r.git | o/r  ->  o/r"""
    m = re.search(r"github\.com[:/]+([^/]+)/([^/\s]+?)(?:\.git)?/?$", url.strip())
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    if re.fullmatch(r"[\w.-]+/[\w.-]+", url.strip()):
        return url.strip()
    raise ValueError(f"not a GitHub repo: {url!r}")


def _auth(token: str) -> list[str]:
    if not token:
        return []
    b = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return ["-c", f"http.extraHeader=Authorization: Basic {b}"]


def _run(args: list[str], cwd=None, token: str = "") -> str:
    r = subprocess.run(["git", *_auth(token), *args], cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        err = r.stderr.replace(token, "***") if token else r.stderr
        raise RuntimeError(f"git {args[0]} failed: {err.strip()[:500]}")
    return r.stdout


def set_identity(repo) -> None:
    gitutil.git(repo, "config", "user.name", BOT_NAME)
    gitutil.git(repo, "config", "user.email", BOT_EMAIL)


def clone(repo_url: str, dest, token: str = "") -> Path:
    """Clone over HTTPS with the token, or by SSH if the URL is git@... (uses your ssh key)."""
    dest = Path(dest)
    if dest.exists() and (dest / ".git").exists():
        _run(["-C", str(dest), "fetch", "origin"], token=token)
        _run(["-C", str(dest), "reset", "--hard", "origin/HEAD"], token=token)
        _run(["-C", str(dest), "clean", "-fdq"], token=token)
    else:
        url = repo_url
        if not url.startswith(("git@", "ssh://", "http")) and "/" in url:
            url = f"https://github.com/{parse_slug(url)}.git"
        _run(["clone", "-q", url, str(dest)], token=token)
    set_identity(dest)
    return dest


def commit_all(repo, message: str) -> bool:
    """Commit everything pending under the factory's own git identity. False if nothing to commit."""
    set_identity(repo)
    gitutil.git(repo, "add", "-A")
    if not gitutil.git(repo, "status", "--porcelain").strip():
        return False
    gitutil.git(repo, "commit", "-qm", message)
    return True


def push_main(repo, token: str = "", branch: str = "main") -> None:
    try:
        _run(["-C", str(repo), "push", "origin", f"HEAD:{branch}"], token=token)
    except RuntimeError:       # someone (e.g. an issue bot) moved main: rebase once, retry
        _run(["-C", str(repo), "pull", "--rebase", "origin", branch], token=token)
        _run(["-C", str(repo), "push", "origin", f"HEAD:{branch}"], token=token)


def fetch_issues(slug: str, token: str, seen: set[int]) -> list[dict]:
    """New open issues (not PRs) not in `seen`. Network errors return []."""
    req = urllib.request.Request(
        f"https://api.github.com/repos/{slug}/issues?state=open&per_page=50&sort=created&direction=asc",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "factory-agent",
                 **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        data = json.loads(urllib.request.urlopen(req, timeout=10).read())
    except Exception:
        return []
    return [{"number": i["number"], "title": i.get("title", ""), "body": i.get("body") or ""}
            for i in data if "pull_request" not in i and i["number"] not in seen]


def comment_issue(slug: str, token: str, number: int, text: str) -> None:
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{slug}/issues/{number}/comments",
            data=json.dumps({"body": text}).encode(), method="POST",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "factory-agent",
                     "Authorization": f"Bearer {token}"})
        urllib.request.urlopen(req, timeout=10).read()
    except Exception:
        pass
