"""Path and secret safety shared by every node that reads or writes files."""
from __future__ import annotations

import fnmatch
import re
from pathlib import Path

SECRET_PATTERNS = [".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*",
                   "secrets*", "credentials*", "*.keystore", ".npmrc", ".pypirc"]

TEST_FILE_RE = re.compile(
    r"(^|/)(tests?|__tests__|spec|specs)/|(^|/)test_[^/]*\.py$|_test\.(py|go)$|"
    r"\.(test|spec)\.[cm]?[jt]sx?$|Tests?\.java$|(^|/)conftest\.py$", re.I)


def norm(path: str) -> str:
    p = path.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def is_secret(path: str) -> bool:
    name = Path(path).name
    return any(fnmatch.fnmatch(name.lower(), p) for p in SECRET_PATTERNS)


def is_test_file(path: str) -> bool:
    return bool(TEST_FILE_RE.search(norm(path)))


def path_problem(repo, path: str) -> str | None:
    """None if `path` is a safe repo-relative path, else the reason."""
    p = norm(path)
    if not p or p.endswith("/"):
        return f"'{path}' is not a file path"
    if Path(p).is_absolute() or re.match(r"^[A-Za-z]:", p):
        return f"'{path}' is absolute; use a path relative to the repo root"
    if ".." in Path(p).parts:
        return f"'{path}' leaves the repo"
    if p.startswith(".git/") or p == ".git":
        return f"'{path}' is inside .git"
    if is_secret(p):
        return f"'{path}' looks like a secret file"
    root = Path(repo).resolve()
    try:
        (root / p).resolve().relative_to(root)
    except ValueError:
        return f"'{path}' leaves the repo"
    return None


def read_text(repo, path: str, limit: int = 8000) -> str:
    t = (Path(repo) / path).read_text(encoding="utf-8", errors="replace")
    return t if len(t) <= limit else t[:limit] + "\n... [truncated]"
