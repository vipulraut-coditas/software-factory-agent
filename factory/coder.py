"""Coding agent: turns plan tasks (and later the QA fix_list) into file edits.

The edit format is JSON with three operations (create / patch / overwrite) so
small open models never have to emit diffs. Test files are protected."""
from __future__ import annotations

import json
import re
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from .events import emit

from .gitutil import all_files, ls_files
from .config import parallel_workers
from .models import CodeEdits, Edit, Review
from .safety import is_test_file, norm, path_problem, read_text
from .structured import StructuredError, ask_json

SYS_CODE = (
    "You are a senior software engineer implementing a reviewed plan. Make the smallest change that "
    "satisfies the plan's criteria and the existing tests. Copy the style of the surrounding code. "
    "Never edit or delete tests. Never hard-code values just to satisfy a test. No extra features, "
    "refactors or libraries. Validate input, handle errors, and never put secrets in code.\n"
    "Edit operations (JSON 'edits' list):\n"
    '- {"op":"create","path":...,"content":<full file>} for a NEW file\n'
    '- {"op":"patch","path":...,"search":<exact existing text, occurs exactly once>,"replace":<new text>} '
    "for small changes to an existing file (copy 'search' exactly, including indentation)\n"
    '- {"op":"overwrite","path":...,"content":<full file>} to rewrite a small existing file.\n'
    "Paths are relative to the repo root.")


def protected_tests(repo, state) -> set[str]:
    allowed = {norm(p) for p in state.get("plan", {}).get("allowed_test_changes", [])}
    prot = {f for f in ls_files(repo) if is_test_file(f)} | {norm(f) for f in state.get("qa_result", {}).get("files", [])}
    return prot - allowed


def apply_edits(repo, edits: list[Edit], protected: set[str], dry: bool = False) -> list[str]:
    """Validate (and unless dry, apply) edits. Returns error strings; nothing is
    written when there is any error."""
    repo = Path(repo)
    errs: list[str] = []
    contents: dict[str, str | None] = {}   # path -> new text
    for e in edits:
        p = norm(e.path)
        pp = path_problem(repo, p)
        if pp:
            errs.append(pp)
            continue
        if p in protected:
            errs.append(f"'{p}' is a protected test file; do not change it")
            continue
        exists = (repo / p).is_file()
        cur = contents[p] if p in contents else ((repo / p).read_text(encoding="utf-8", errors="replace") if exists else None)
        if e.op == "create":
            if cur is not None:
                errs.append(f"create '{p}': file already exists; use patch or overwrite")
            else:
                contents[p] = e.content
        elif e.op == "overwrite":
            if cur is None:
                errs.append(f"overwrite '{p}': file does not exist; use create")
            else:
                contents[p] = e.content
        else:
            if cur is None:
                errs.append(f"patch '{p}': file does not exist; use create")
            elif not e.search:
                errs.append(f"patch '{p}': 'search' is empty")
            elif cur.count(e.search) != 1:
                errs.append(f"patch '{p}': 'search' text occurs {cur.count(e.search)} times (must be exactly 1); "
                            "copy it exactly from the file")
            else:
                contents[p] = cur.replace(e.search, e.replace, 1)
    if errs or dry:
        return errs
    for p, text in contents.items():
        f = repo / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text or "", encoding="utf-8")
    return []


def _files_for(repo, tracked: set[str], names: list[str], budget=36000):
    out, used = [], 0
    for n in dict.fromkeys(norm(x) for x in names):
        if n in tracked and (Path(repo) / n).is_file():
            t = read_text(repo, n, 9000)
            if used + len(t) > budget:
                break
            used += len(t)
            out.append((n, t))
    return out


def schedule_tasks(tasks: list[dict], work, workers: int) -> None:
    """Run work(task) for every task, up to `workers` at a time. A task starts only when everything it
    depends_on has finished and no running task touches the same files. Plan order is the priority."""
    ids = {t["id"] for t in tasks}
    finished: set[str] = set()
    pending = list(tasks)
    running: dict = {}                     # future -> task
    footprint = lambda t: {norm(f) for f in t.get("files", []) + t.get("new_files", [])}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        while pending or running:
            busy = set().union(*(footprint(t) for t in running.values())) if running else set()
            for t in list(pending):
                if len(running) >= workers:
                    break
                deps = [d for d in t.get("depends_on", []) if d in ids and d != t["id"]]
                if all(d in finished for d in deps) and not (footprint(t) & busy):
                    pending.remove(t)
                    running[ex.submit(work, t)] = t
                    busy |= footprint(t)
            if not running and pending:    # circular depends_on: never deadlock, just run the next one
                t = pending.pop(0)
                running[ex.submit(work, t)] = t
            if running:
                done, _ = wait(running, return_when=FIRST_COMPLETED)
                for f in done:
                    finished.add(running.pop(f)["id"])
                    f.result()


def make_coder(llm, reporter=None):
    def code(state: dict) -> dict:
        repo, run_dir = Path(state["repo_path"]), state["run_dir"]
        plan = state["plan"]
        fix_list = state.get("fix_list") or []
        prot = protected_tests(repo, state)
        rnd = state.get("round", 0)
        qa_files = state.get("qa_result", {}).get("files", [])
        tests_blob = "\n\n".join(f"=== {p} (READ-ONLY test) ===\n{read_text(repo, p, 6000)}" for p in qa_files if (repo / p).is_file())
        repo_lock, note_lock = threading.Lock(), threading.Lock()
        notes: list[str] = []
        active = [0]

        def busy(delta: int) -> None:
            with note_lock:
                active[0] += delta
                if reporter:
                    reporter.update(agents=active[0])

        def one_call(kind, task, fix_text="", worker=""):
            """One coder model call. Returns (ok, files_edited, notes)."""
            with repo_lock:
                tracked = set(all_files(repo))
            tid = task["id"] if task else "FIX"
            if kind == "task":
                names = task["files"]
                goal = f"Implement ONLY this task:\n{json.dumps(task, indent=1)}"
                if fix_text:
                    goal += "\n\nAn independent QA review of your first attempt found these problems. Fix them:\n" + fix_text
                    names = names + task.get("new_files", [])
            else:
                mentioned = [f for f in tracked if f in "\n".join(map(str, fix_list))]
                names = mentioned + [f for t in plan["tasks"] for f in t["files"] + t["new_files"]]
                goal = ("The QA gate rejected the previous attempt. Fix ALL of these problems:\n"
                        + "\n".join(f"- {x}" for x in fix_list))
            with repo_lock:
                cur = "\n\n".join(f"=== {p} ===\n{t}" for p, t in _files_for(repo, tracked, names)) or "(no existing files)"
            prompt = (f"REQUEST:\n{plan['request']}\n\nPLAN:\n{json.dumps(plan, indent=1)}\n\n{goal}\n\n"
                      f"CURRENT FILES:\n{cur}\n\nTESTS THE CHANGE MUST PASS:\n{tests_blob or '(none)'}\n\n"
                      f"Protected (never edit): {sorted(prot)[:30]}")
            if state.get("standards"):   # e.g. UI-library rules shipped inside node_modules
                prompt += f"\n\nPROJECT RULES YOU MUST FOLLOW:\n{state['standards'][:8000]}"
            edits = ask_json(llm, prompt, SYS_CODE, CodeEdits, agent=f"coder.round{rnd}" + (f".{tid}" if worker else ""),
                             run_dir=run_dir,
                             check=lambda ce: apply_edits(repo, ce.edits, prot, dry=True)
                             or ([] if ce.edits else ["no edits returned"]))
            with repo_lock:
                apply_edits(repo, edits.edits, prot)
            return [e.path for e in edits.edits], edits.notes

        def review_task(task, paths) -> list[dict]:
            """QA agent for ONE task, right after it was coded: independent review of just those files."""
            from .verify import DEFAULT_STANDARDS, SYS_REVIEW
            with repo_lock:
                tracked = set(all_files(repo))
                body = "\n\n".join(f"=== {p} ===\n{t}" for p, t in _files_for(repo, tracked, paths, budget=30000))
            crit = [c for c in plan["criteria"] if c["id"] in task.get("criteria", [])] or plan["criteria"]
            rv = ask_json(llm, f"PLAN CRITERIA:\n{json.dumps(crit, indent=1)}\n\nTASK:\n{json.dumps(task, indent=1)}\n\n"
                               f"FILES AFTER THE CHANGE:\n{body}",
                          SYS_REVIEW.format(standards=state.get("standards") or DEFAULT_STANDARDS), Review,
                          agent=f"qa.review.task.{task['id']}", run_dir=run_dir)
            return [f.model_dump() for f in rv.findings]

        def do_task(task):
            tid = task["id"]
            busy(+1)
            try:
                emit(run_dir, "task_start", task=tid, kind="task", round=rnd)
                try:
                    paths, note = one_call("task", task, worker="t")
                except StructuredError as e:
                    with note_lock:
                        notes.append(f"coder failed on task {tid}: {e}")
                    emit(run_dir, "task_end", task=tid, ok=False, round=rnd, detail=str(e)[:200])
                    return
                emit(run_dir, "task_end", task=tid, ok=True, round=rnd, detail=(note or "")[:200], files=paths[:10])
                with note_lock:
                    notes.append(note)
                # ---- QA for this task starts now, while other tasks are still being coded
                emit(run_dir, "task_qa_start", task=tid, round=rnd)
                try:
                    found = review_task(task, paths)
                except StructuredError as e:
                    emit(run_dir, "task_qa_end", task=tid, ok=True, findings=0, detail=f"review skipped: {str(e)[:120]}")
                    return
                bad = [f for f in found if f["severity"] in ("Critical", "High")]
                emit(run_dir, "task_qa_end", task=tid, ok=not bad, findings=len(found), blocking=len(bad),
                     detail="; ".join(f["title"] for f in bad)[:200])
                if bad:     # one immediate fix pass for this task; the final gate still decides the verdict
                    text = "\n".join(f"- [{f['severity']}] {f['title']} ({f['file']}:{f['line']}) input: {f['input']} "
                                     f"expected: {f['expected']} actual: {f['actual']}" for f in bad)
                    emit(run_dir, "task_start", task=tid, kind="task_fix", round=rnd)
                    try:
                        paths2, note2 = one_call("task", task, fix_text=text, worker="t")
                        emit(run_dir, "task_end", task=tid, ok=True, round=rnd, detail=("fixed after QA: " + (note2 or ""))[:200],
                             files=sorted(set(paths + paths2))[:10])
                    except StructuredError as e:
                        emit(run_dir, "task_end", task=tid, ok=True, round=rnd, detail=f"QA fix not applied: {str(e)[:120]}", files=paths[:10])
            finally:
                busy(-1)

        if fix_list:    # round >= 1: one call that fixes the problems
            emit(run_dir, "task_start", task="FIX", kind="fix", round=rnd)
            busy(+1)
            try:
                paths, note = one_call("fix", None)
                notes.append(note)
                emit(run_dir, "task_end", task="FIX", ok=True, round=rnd, detail=(note or "")[:200], files=paths[:10])
            except StructuredError as e:
                notes.append(f"coder failed on fix: {e}")
                emit(run_dir, "task_end", task="FIX", ok=False, round=rnd, detail=str(e)[:200])
            finally:
                busy(-1)
        else:           # first pass: independent tasks in parallel, each followed by its own QA review
            schedule_tasks(plan["tasks"], do_task, parallel_workers())
        return {"message": " | ".join(n for n in notes if n)[:1000]}

    return code
