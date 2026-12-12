"""QA nodes that run BEFORE any code changes: baseline (code) and write_tests (model)."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .gitutil import head_commit, ls_files
from .models import Plan, TestPlan
from .repo_map import SRC_EXT
from .safety import is_test_file, norm, path_problem, read_text
from .structured import StructuredError, ask_json
from .testrun import run_tests

SYS_QA = (
    "You are a senior QA engineer. Assume the change will be broken. Copy the existing test framework, "
    "folder, naming and fixtures. Write at least one test for every pass condition, through the public "
    "interface only. Then add negative, boundary, access, repeated-request and old-behaviour tests where "
    "they apply. Put the condition id in each test name. No real services, random data or clock. At most "
    "25 tests. Do not test behaviour the plan does not ask for.\n"
    "Rules: the code under test is NOT written yet, so import it from the paths the plan names (new_files / "
    "files) and expect the tests to fail until the feature exists. Put the criterion id in the test name "
    "like test_ac1_rejects_empty_name (or 'AC1: ...' in JS titles). Every plan criterion needs an entry in "
    "'tests'. Write complete, runnable test files, new files only (never an existing path).")


# ---------------------------------------------------------------- baseline
def make_baseline(settings):
    def baseline(state: dict) -> dict:
        repo, run_dir = state["repo_path"], state["run_dir"]
        commit = head_commit(repo)
        tr = run_tests(repo, state["test_cmd"], state["junit_glob"], settings.test_timeout, run_dir)
        if not tr.found_xml:
            why = "timed out" if tr.timed_out else f"exit code {tr.rc}"
            return {"verdict": "BLOCKED", "baseline_commit": commit,
                    "message": f"Baseline: test command produced no JUnit results ({why}). "
                               f"Command: {state['test_cmd']}\n--- output tail ---\n{tr.output[-1500:]}"}
        data = {"commit": commit, "rc": tr.rc, "tests": {k: v["status"] for k, v in tr.results.items()}}
        (Path(run_dir) / "baseline.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        return {"baseline_commit": commit}

    return baseline


# ------------------------------------------------------------- write_tests
def test_dirs(repo, files: list[str]) -> list[str]:
    dirs = {str(Path(f).parent).replace("\\", "/") for f in files
            if is_test_file(f) and Path(f).suffix.lower() in SRC_EXT}
    dirs.discard(".")
    if dirs:
        return sorted(dirs)
    if (Path(repo) / "pom.xml").exists():
        return ["src/test/java"]
    return ["tests"]


def pick_examples(repo, files: list[str], plan: dict, n=2, per_file=5000):
    cands = [f for f in files if is_test_file(f) and Path(f).suffix.lower() in SRC_EXT
             and Path(f).name != "conftest.py"]
    words = {w for t in plan.get("tasks", []) for p in t.get("files", []) + t.get("new_files", [])
             for w in re.findall(r"[a-z]+", Path(p).stem.lower())}

    def score(f):
        stem = set(re.findall(r"[a-z]+", Path(f).stem.lower()))
        return (-len(stem & words), len((Path(repo) / f).read_bytes()))
    out = [(f, read_text(repo, f, per_file)) for f in sorted(cands, key=score)[:n]]
    conf = [f for f in files if Path(f).name == "conftest.py"]
    if conf:
        out.append((conf[0], read_text(repo, conf[0], 3000)))
    return out


SETUP_RE = re.compile(r"SyntaxError|IndentationError|TabError|fixture '.*' not found|NameError|"
                      r"ImportError|ModuleNotFoundError|Cannot find module|SyntaxError|cannot find symbol|"
                      r"error: .*expected|compilation (failed|error)", re.I)


def setup_errors(tr, plan: dict) -> list[str]:
    """Errors caused by the test files themselves (not by the feature being missing)."""
    stems = {Path(p).stem.lower() for t in plan.get("tasks", []) for p in t.get("files", []) + t.get("new_files", [])}
    msgs = [f"{k}: {v['msg']}" for k, v in tr.results.items() if v["status"] == "error"]
    if not tr.results:
        msgs.append(tr.output[-1500:])
    bad = []
    for m in msgs:
        if not SETUP_RE.search(m):
            continue
        if re.search(r"ImportError|ModuleNotFoundError|Cannot find module", m):
            if any(s and s in m.lower() for s in stems):
                continue  # importing the module the plan will create: expected
        bad.append(m[:500])
    return bad[:5]


def make_write_tests(llm, settings):
    def write_tests(state: dict) -> dict:
        repo, run_dir = Path(state["repo_path"]), state["run_dir"]
        plan = Plan.model_validate(state["plan"])
        files = ls_files(repo)
        tdirs = test_dirs(repo, files)
        examples = pick_examples(repo, files, state["plan"])
        ex_blob = "\n\n".join(f"=== {p} ===\n{t}" for p, t in examples) or "(no existing tests: use pytest style for Python)"
        base = (f"PLAN:\n{json.dumps(state['plan'], indent=1)}\n\nREPO MAP:\n{state.get('repo_map', '')[:6000]}\n\n"
                f"EXISTING TEST EXAMPLES:\n{ex_blob}\n\nNew test files must live under one of: {tdirs}")
        created: set[str] = set()

        def make_check(ids: set[str]):
          def check(tp: TestPlan) -> list[str]:
            return _check(tp, ids)
          return check

        def _check(tp: TestPlan, ids: set[str]) -> list[str]:
            errs = []
            for f in tp.files:
                p = path_problem(repo, f.path)
                np_ = norm(f.path)
                if p:
                    errs.append(p)
                elif not any(np_.startswith(d.rstrip("/") + "/") for d in tdirs):
                    errs.append(f"'{f.path}' is not under a test folder {tdirs}")
                elif (repo / np_).exists() and np_ not in created:
                    errs.append(f"'{f.path}' already exists; never overwrite existing files, choose a new name")
                elif not f.content.strip():
                    errs.append(f"'{f.path}' is empty")
            have = {t.criterion for t in tp.tests}
            for c in plan.criteria:
                if c.id in ids and c.id not in have:
                    errs.append(f"no test listed for criterion {c.id}")
            return errs

        def clear():
            for c in created:
                (repo / c).unlink(missing_ok=True)
            created.clear()

        def write(tp: TestPlan):
            clear()
            for f in tp.files:
                p = repo / norm(f.path)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(f.content, encoding="utf-8")
                created.add(norm(f.path))

        CHUNK = int(os.getenv("FACTORY_QA_CHUNK", "3"))   # criteria per model call keeps replies small and complete

        def generate(extra: str = "") -> TestPlan:
            """Ask for tests a few criteria at a time, then merge. Raises StructuredError."""
            from concurrent.futures import ThreadPoolExecutor
            from .config import parallel_workers
            crits = plan.criteria
            parts = [crits[i:i + CHUNK] for i in range(0, len(crits), CHUNK)]

            def one(n_part):
                n, part = n_part
                ids = {c.id for c in part}
                ask = (base + f"\n\nWRITE TESTS ONLY FOR THESE CRITERIA: {sorted(ids)}. Put them in ONE new file named "
                       f"tests/test_part{n}_<topic>.py (or the matching test folder/extension). Other criteria are handled in other calls. "
                       "Every listed criterion needs at least one test whose name contains its id, and every test must be listed in `tests`." + extra)
                tp_part = ask_json(llm, ask, SYS_QA, TestPlan, agent="qa.write_tests", run_dir=run_dir, check=make_check(ids))
                for f in tp_part.files:
                    created.add(norm(f.path))     # so other chunks do not reuse the name
                return tp_part

            # chunks are independent model calls (each writes its own file), so run them side by side, in order of merge
            with ThreadPoolExecutor(max_workers=parallel_workers()) as ex:
                results = list(ex.map(one, list(enumerate(parts, 1))))
            files, tests, notes = [], [], []
            for tp_part in results:
                files += tp_part.files
                tests += tp_part.tests
                notes += tp_part.assumptions
            return TestPlan(files=files, tests=tests, assumptions=notes)

        tp, tr, extra = None, None, ""
        for attempt in range(3):  # first try + 2 fixes for the tests' own setup errors
            try:
                clear()
                tp = generate(extra)
            except StructuredError as e:
                clear()
                return {"verdict": "BLOCKED", "message": f"QA could not produce valid tests: {e}"}
            write(tp)
            tr = run_tests(repo, state["test_cmd"], state["junit_glob"], settings.test_timeout, run_dir)
            bad = setup_errors(tr, state["plan"])
            if not bad:
                break
            extra = ("\n\nYour previous tests had setup/syntax/import errors (not assertion failures). Fix them:\n"
                     + "\n".join(f"- {b}" for b in bad))
        qa = {"files": sorted(created), "tests": [t.model_dump() for t in tp.tests],
              "assumptions": tp.assumptions,
              "unresolved_setup_errors": setup_errors(tr, state["plan"]) if tr else []}
        (Path(run_dir) / "qa_tests.json").write_text(json.dumps(qa, indent=2), encoding="utf-8")
        return {"qa_result": qa}

    return write_tests
