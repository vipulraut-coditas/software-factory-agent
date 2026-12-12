from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import load_settings
from .llm import build_llm
from .runner import run_factory


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="factory", description="Autonomous Planner + QA + Coder agent factory (open models).")
    ap.add_argument("request", help="problem statement text, or @path/to/file.md")
    ap.add_argument("--repo", default=".", help="repo or folder to change (never modified; work is done on a copy)")
    ap.add_argument("--test-cmd", default="", help="override auto-detected test command ({run_dir} is replaced)")
    ap.add_argument("--junit-glob", default="", help="where JUnit XML lands (default: auto)")
    ap.add_argument("--standards", default="", help="coding standards the reviewer enforces")
    ap.add_argument("--run-dir", default="", help="default: ~/.factory/runs/<timestamp>")
    ap.add_argument("--apply", action="store_true", help="on PASS, apply the patch to --repo on a new branch")
    ap.add_argument("--model", default="", help="override FACTORY_MODEL")
    a = ap.parse_args(argv)
    request = Path(a.request[1:]).read_text(encoding="utf-8") if a.request.startswith("@") else a.request
    s = load_settings()
    if a.model:
        s.model = a.model
    out = run_factory(request, a.repo, build_llm(s), s, test_cmd=a.test_cmd, junit_glob=a.junit_glob,
                      standards=a.standards, run_dir=a.run_dir, apply=a.apply)
    print(json.dumps(out["summary"], indent=2))
    return {"PASS": 0, "FAIL": 1, "STOP": 2, "BLOCKED": 3}.get(out.get("verdict", ""), 1)


if __name__ == "__main__":
    sys.exit(main())
