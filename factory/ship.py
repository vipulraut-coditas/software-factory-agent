"""Ship a PASSing patch: apply -> commit -> SECOND CHECK on a fresh clone -> push.

The writer (coder) is never the only checker: after the verify gate, this step re-installs and
re-runs every test on a fresh clone of the commit, exactly as the judges will. Any previously
passing test that fails or vanishes means the commit is rolled back and NOT pushed."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from .events import emit
from . import browser, githubio, gitutil, setup_env
from .testrun import run_tests


def fresh_clone_check(src, run_dir, baseline: dict, test_cmd: str, junit_glob: str, timeout: int) -> dict:
    dest = Path(run_dir) / "fresh_check"
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    gitutil.git(".", "clone", "-q", "--local", str(src), str(dest))
    inst = setup_env.install(dest, run_dir)
    pre = setup_env.pre_test(dest)
    tr = run_tests(dest, test_cmd, junit_glob, timeout, run_dir)
    problems = []
    if inst["rc"] not in (0, None) and not tr.found_xml:
        problems.append(f"install failed: {inst['cmd']}")
    if pre.get("rc") not in (0, None):
        problems.append(f"pre-test setup failed: {pre.get('cmd')}")
    if not tr.found_xml:
        problems.append("fresh clone: tests produced no results")
    for tid, st in (baseline.get("tests") or {}).items():
        if st == "pass":
            now = tr.results.get(tid, {}).get("status", "missing")
            if now != "pass":
                problems.append(f"previously passing test now {now}: {tid}")
    passed = sum(v["status"] == "pass" for v in tr.results.values())
    return {"ok": not problems, "problems": problems[:20], "passed": passed,
            "failed": len(tr.results) - passed, "dir": str(dest)}


def ship(src, patch_path, run_dir, settings, test_cmd: str, junit_glob: str, *, token: str = "",
         push: bool = True, branch: str = "main", before_commit=None, message: str = "") -> dict:
    src, run_dir = Path(src), Path(run_dir)
    result = {"pushed": False, "ok": False, "reasons": []}
    prev = gitutil.head_commit(src)
    emit(run_dir, "stage_start", stage="ship", now="Applying patch, fresh-clone check")
    try:
        githubio.set_identity(src)
        gitutil.git(src, "apply", "--index", str(patch_path))
        if before_commit:
            before_commit()
        if not githubio.commit_all(src, message or "factory: implement requested change"):
            result["reasons"].append("nothing to commit")
            return result
        baseline = {}
        try:
            baseline = json.loads((run_dir / "baseline.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        chk = fresh_clone_check(src, run_dir, baseline, test_cmd, junit_glob, settings.test_timeout)
        result["fresh_check"] = chk
        result["browser"] = browser.smoke(chk["dir"], run_dir)   # advisory: ok=None means skipped
        if result["browser"].get("ok") is False:
            chk["problems"].append("browser smoke check failed: " + result["browser"].get("detail", ""))
            chk["ok"] = False
        if not chk["ok"]:
            result["reasons"] = chk["problems"]
            gitutil.git(src, "reset", "--hard", prev)
            return result
        result["ok"] = True
        if push:
            githubio.push_main(src, token, branch)
            result["pushed"] = True
        result["commit"] = gitutil.head_commit(src)
        return result
    except Exception as e:
        result["reasons"].append(f"{type(e).__name__}: {str(e)[:300]}")
        try:
            gitutil.git(src, "reset", "--hard", prev, check=False)
        except Exception:
            pass
        return result
    finally:
        emit(run_dir, "stage_end", stage="ship", status="done" if result["ok"] else "blocked",
             verdict="PASS" if result["ok"] else "BLOCKED", detail="; ".join(result["reasons"])[:300],
             pushed=result["pushed"])
        try:
            (run_dir / "ship.json").write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
        except OSError:
            pass
