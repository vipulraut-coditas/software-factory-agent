"""Coding agent: turns plan tasks (and later the QA fix_list) into file edits.

The edit format is JSON with three operations (create / patch / overwrite) so
small open models never have to emit diffs. Test files are protected."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .events import emit

from .gitutil import all_files, ls_files
from .models import CodeEdits, Edit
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


def make_coder(llm):
    def code(state: dict) -> dict:
        repo, run_dir = Path(state["repo_path"]), state["run_dir"]
        plan = state["plan"]
        fix_list = state.get("fix_list") or []
        prot = protected_tests(repo, state)
        rnd = state.get("round", 0)
        qa_files = state.get("qa_result", {}).get("files", [])
        tests_blob = "\n\n".join(f"=== {p} (READ-ONLY test) ===\n{read_text(repo, p, 6000)}" for p in qa_files if (repo / p).is_file())

        if fix_list:    # round >= 1: one call that fixes the problems
            jobs = [("fix", None)]
        else:           # first pass: one call per planned task, in order
            jobs = [("task", t) for t in plan["tasks"]]
        notes = []
        for kind, task in jobs:
            tracked = set(all_files(repo))
            tid = task["id"] if task else "FIX"
            emit(run_dir, "task_start", task=tid, kind=kind, round=rnd)
            if kind == "task":
                names = task["files"]
                goal = f"Implement ONLY this task:\n{json.dumps(task, indent=1)}"
            else:
                mentioned = [f for f in tracked if f in "\n".join(map(str, fix_list))]
                names = mentioned + [f for t in plan["tasks"] for f in t["files"] + t["new_files"]]
                goal = ("The QA gate rejected the previous attempt. Fix ALL of these problems:\n"
                        + "\n".join(f"- {x}" for x in fix_list))
            cur = "\n\n".join(f"=== {p} ===\n{t}" for p, t in _files_for(repo, tracked, names)) or "(no existing files)"
            prompt = (f"REQUEST:\n{plan['request']}\n\nPLAN:\n{json.dumps(plan, indent=1)}\n\n{goal}\n\n"
                      f"CURRENT FILES:\n{cur}\n\nTESTS THE CHANGE MUST PASS:\n{tests_blob or '(none)'}\n\n"
                      f"Protected (never edit): {sorted(prot)[:30]}")
            if state.get("standards"):   # e.g. UI-library rules shipped inside node_modules
                prompt += f"\n\nPROJECT RULES YOU MUST FOLLOW:\n{state['standards'][:8000]}"
            try:
                edits = ask_json(llm, prompt, SYS_CODE, CodeEdits, agent=f"coder.round{rnd}", run_dir=run_dir,
                                 check=lambda ce: apply_edits(repo, ce.edits, prot, dry=True)
                                 or ([] if ce.edits else ["no edits returned"]))
            except StructuredError as e:
                notes.append(f"coder failed on {kind} {task['id'] if task else ''}: {e}")
                emit(run_dir, "task_end", task=tid, ok=False, round=rnd, detail=str(e)[:200])
                continue
            apply_edits(repo, edits.edits, prot)
            notes.append(edits.notes)
            emit(run_dir, "task_end", task=tid, ok=True, round=rnd, detail=(edits.notes or "")[:200],
                 files=[e.path for e in edits.edits][:10])
        return {"message": " | ".join(n for n in notes if n)[:1000]}

    return code
