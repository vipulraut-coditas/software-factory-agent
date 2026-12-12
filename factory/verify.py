"""verify node: QA gate (code) + review (model) + verdict (code). The model never decides the verdict."""
from __future__ import annotations

import hashlib

from .events import emit
import json
import re
from pathlib import Path

from . import gitutil
from .models import Plan, Review
from .safety import is_test_file, norm
from .structured import StructuredError, ask_json
from .testrun import run_tests

SYS_REVIEW = (
    "You are a senior QA reviewer. Look only at this change: missing validation or access check, "
    "unhandled errors, secrets, values hard-coded to satisfy tests, unrelated edits, broken coding "
    "standards: {standards}. Report Critical or High only when you can name the input that breaks it.\n"
    "Return {{\"findings\": []}} when the change is fine. Do not invent problems.")

DEFAULT_STANDARDS = "follow the style of the surrounding code; no dead code; no debug prints"


def criterion_hit(cid: str, test_id: str) -> bool:
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(cid.lower())}(?!\d)", test_id.lower()))


def gate(state: dict, tr, baseline: dict) -> list[str]:
    """Plain-code QA gate. Returns the list of problems (empty = clean)."""
    problems: list[str] = []
    repo = state["repo_path"]
    plan = state["plan"]
    base_tests: dict = baseline["tests"]

    # 1. test command failed / no results (BLOCKED is decided by the caller)
    if tr.found_xml and tr.rc not in (0, None) and not any(v["status"] in ("fail", "error") for v in tr.results.values()) \
            and tr.results:
        problems.append(f"test command exited with code {tr.rc} although no test failed:\n{tr.output[-500:]}")

    # 2. newly failing tests (includes new QA tests that fail)
    for tid, r in sorted(tr.results.items()):
        if r["status"] in ("fail", "error") and base_tests.get(tid) != "fail" and base_tests.get(tid) != "error":
            problems.append(f"test fails: {tid} -> {r['msg'][:300] or r['status']}")

    # 3. old tests that vanished or are now skipped
    for tid, st in sorted(base_tests.items()):
        if st == "pass":
            now = tr.results.get(tid)
            if now is None:
                problems.append(f"old test disappeared: {tid}")
            elif now["status"] == "skip":
                problems.append(f"old test is now skipped: {tid}")

    # 4. existing test files with removed lines
    allowed = {norm(p) for p in plan.get("allowed_test_changes", [])}
    for path, (_added, removed) in gitutil.numstat(repo, state["baseline_commit"]).items():
        if removed > 0 and is_test_file(path) and norm(path) not in allowed:
            problems.append(f"existing test file weakened ({removed} lines removed): {path}. "
                            "Restore it; fix the code, not the test.")

    # 5. every criterion needs a test that ran and passed
    qa_tests = state.get("qa_result", {}).get("tests", [])
    for c in plan["criteria"]:
        names = [t["name"] for t in qa_tests if t["criterion"] == c["id"]]
        ok = any(r["status"] == "pass" and (criterion_hit(c["id"], tid) or any(n and n in tid for n in names))
                 for tid, r in tr.results.items())
        if not ok:
            problems.append(f"criterion {c['id']} ('{c['text'][:80]}') has no passing test")
    return problems


def make_verify(llm, settings):
    def verify(state: dict) -> dict:
        repo, run_dir = state["repo_path"], state["run_dir"]
        rnd = state.get("round", 0) + 1
        baseline = json.loads((Path(run_dir) / "baseline.json").read_text(encoding="utf-8"))
        tr = run_tests(repo, state["test_cmd"], state["junit_glob"], settings.test_timeout, run_dir)

        rdir = Path(run_dir) / f"round_{rnd}"
        rdir.mkdir(parents=True, exist_ok=True)
        blocked = not tr.found_xml or (not tr.results and tr.rc not in (0,))
        problems = [] if blocked else gate(state, tr, baseline)

        findings, review_err = [], ""
        qa_files = state.get("qa_result", {}).get("files", [])
        d = gitutil.diff(repo, state["baseline_commit"], exclude=qa_files)
        if not blocked and d.strip():
            try:
                standards = state.get("standards") or DEFAULT_STANDARDS
                rv = ask_json(llm, f"PLAN:\n{json.dumps(state['plan'], indent=1)}\n\nGIT DIFF:\n{d[:30000]}",
                              SYS_REVIEW.format(standards=standards), Review, agent="qa.review", run_dir=run_dir)
                findings = [f.model_dump() for f in rv.findings]
            except StructuredError as e:
                review_err = str(e)[:300]
        crit = [f for f in findings if f["severity"] in ("Critical", "High")]
        logged = [f for f in findings if f["severity"] not in ("Critical", "High")]
        for f in crit:
            problems.append(f"[{f['severity']}] {f['title']} ({f['file']}:{f['line']}) input: {f['input']} "
                            f"expected: {f['expected']} actual: {f['actual']}")

        # ---- verdict: plain code
        sig = hashlib.sha1("\n".join(sorted(problems)).encode()).hexdigest()
        history = list(state.get("history", []))
        message = ""
        if blocked:
            verdict = "BLOCKED"
            message = ("Tests could not run: no JUnit results "
                       + ("(timeout)" if tr.timed_out else f"(exit {tr.rc})") + "\n" + tr.output[-1200:])
        elif not problems:
            verdict = "PASS"
        elif history and history[-1] == sig:
            verdict, message = "STOP", "The same problems repeated in two rounds in a row; giving up."
        elif rnd >= settings.max_rounds:
            verdict, message = "STOP", f"Still failing after {rnd} rounds."
        else:
            verdict = "FAIL"
        history.append(sig)

        qa_tests = state.get("qa_result", {}).get("tests", [])
        crit_status = {}
        for c in state["plan"]["criteria"]:
            names = [t["name"] for t in qa_tests if t["criterion"] == c["id"]]
            hits = [(tid, r["status"]) for tid, r in tr.results.items()
                    if criterion_hit(c["id"], tid) or any(n and n in tid for n in names)]
            crit_status[c["id"]] = {"status": ("pass" if any(s == "pass" for _, s in hits) and
                                               not any(s in ("fail", "error") for _, s in hits)
                                               else "fail" if hits else "no_test"),
                                    "tests": [t for t, _ in hits][:6]}
        report = {"round": rnd, "criteria": crit_status, "verdict": verdict, "problems": problems, "findings": findings,
                  "review_error": review_err, "tests": {"total": len(tr.results),
                  "passed": sum(v["status"] == "pass" for v in tr.results.values())}, "message": message}
        emit(run_dir, "round_result", round=rnd, verdict=verdict, problems=len(problems),
             passed=report["tests"]["passed"], total=report["tests"]["total"])
        (rdir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        md = [f"# Round {rnd}: {verdict}", "", f"Tests: {report['tests']['passed']}/{report['tests']['total']} passed", ""]
        md += ["## Problems", *([f"- {p}" for p in problems] or ["- none"]), "", "## Findings"]
        md += [f"- [{f['severity']}] {f['title']} ({f['file']}:{f['line']})" for f in findings] or ["- none"]
        if message:
            md += ["", "## Message", message]
        (rdir / "report.md").write_text("\n".join(md), encoding="utf-8")

        return {"round": rnd, "verdict": verdict, "fix_list": problems if verdict == "FAIL" else [],
                "history": history, "message": message or state.get("message", ""),
                "findings_log": list(state.get("findings_log", [])) + logged}

    return verify
