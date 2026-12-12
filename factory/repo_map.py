"""repo_map: plain code, no model. Key files + symbols of every source file."""
from __future__ import annotations

import ast
import re
from pathlib import Path

from .gitutil import ls_files
from .safety import is_secret, is_test_file

LIMIT = 12000
KEY_FILES = {"package.json", "pyproject.toml", "pom.xml", "build.gradle", "build.gradle.kts",
             "requirements.txt", "setup.py", "setup.cfg", "go.mod", "Cargo.toml", "Gemfile",
             "composer.json", "Makefile", "tox.ini", "pytest.ini", "jest.config.js", "tsconfig.json",
             "Dockerfile", "docker-compose.yml"}
SRC_EXT = {".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".kt", ".go", ".rb", ".php", ".cs",
           ".rs", ".mjs", ".cjs"}

JS_RE = re.compile(
    r"(?:function\s+(\w+))|(?:class\s+(\w+))|(?:(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>)"
    r"|(?:(?:app|router|server)\.(get|post|put|patch|delete|use)\(\s*['\"`]([^'\"`]+))")
GENERIC_RE = re.compile(
    r"(?:\b(?:class|interface|enum|struct|trait)\s+(\w+))|(?:\bfunc\s+(?:\([^)]*\)\s*)?(\w+))"
    r"|(?:\bdef\s+(\w+))|(?:\bfn\s+(\w+))"
    r"|(?:@(Get|Post|Put|Patch|Delete|Request)Mapping\((?:[^\"')]*[\"'])?([^\"')]*))"
    r"|(?:\b(?:public|private|protected|static)[\w<>\[\], ]*\s+(\w+)\s*\()")
PY_ROUTE_RE = re.compile(r"@\w+\.(get|post|put|patch|delete|route)\(\s*['\"]([^'\"]+)")


def _py_symbols(text: str) -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out = []
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(n.name + "()")
        elif isinstance(n, ast.ClassDef):
            meths = [m.name for m in n.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))]
            out.append(f"class {n.name}" + (f"[{','.join(meths[:12])}]" if meths else ""))
    out += [f"{m} {p}" for m, p in PY_ROUTE_RE.findall(text)]
    return out


def _generic_symbols(text: str, ext: str) -> list[str]:
    out, seen = [], set()
    rx = JS_RE if ext in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"} else GENERIC_RE
    for m in rx.finditer(text):
        g = [x for x in m.groups() if x]
        if not g:
            continue
        s = " ".join(g) if len(g) == 2 and g[0].lower() in {"get", "post", "put", "patch", "delete", "use", "request"} else g[0]
        if s not in seen and s not in {"if", "for", "while", "switch", "catch", "return"}:
            seen.add(s)
            out.append(s)
    return out[:40]


def symbols_of(repo: Path, rel: str) -> list[str]:
    ext = Path(rel).suffix.lower()
    try:
        text = (repo / rel).read_text(encoding="utf-8", errors="replace")[:200_000]
    except OSError:
        return []
    return _py_symbols(text) if ext == ".py" else _generic_symbols(text, ext)


def build_repo_map(repo_path, limit: int = LIMIT) -> str:
    repo = Path(repo_path)
    files = [f for f in ls_files(repo) if not is_secret(f)]
    key = [f for f in files if Path(f).name in KEY_FILES or Path(f).name.lower().startswith("readme")]
    src = [f for f in files if Path(f).suffix.lower() in SRC_EXT]
    src.sort(key=lambda f: (is_test_file(f), f))   # production code first
    lines = ["# Key files", *key[:40], "", "# Source files (path: symbols)"]
    for f in src:
        syms = symbols_of(repo, f)
        lines.append(f"{f}: {', '.join(syms)}" if syms else f)
    other = len(files) - len(key) - len(src)
    if other > 0:
        lines.append(f"# ... plus {other} other files (docs, config, assets)")
    out, total = [], 0
    for i, line in enumerate(lines):
        if total + len(line) + 1 > limit - 60:
            out.append(f"# ... truncated, {len(lines) - i} more lines")
            break
        out.append(line)
        total += len(line) + 1
    if len(src) == 0:
        out.append("# (no source files yet: this is a new/empty project)")
    return "\n".join(out)
