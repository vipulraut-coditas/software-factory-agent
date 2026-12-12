from __future__ import annotations

from typing import Any, TypedDict


class FactoryState(TypedDict, total=False):
    request: str          # the problem statement
    repo_path: str        # working copy the agents edit
    test_cmd: str         # command that runs the tests and writes JUnit XML
    junit_glob: str       # where the JUnit XML lands
    run_dir: str          # outside the repo: plans, reports, usage.jsonl
    repo_map: str
    plan: dict            # Plan.model_dump()
    qa_result: dict       # {files, tests, assumptions}
    fix_list: list        # problems for the coding agent
    round: int
    verdict: str          # "", PASS, FAIL, BLOCKED, STOP
    # extras
    baseline_commit: str
    standards: str        # coding standards the reviewer enforces
    message: str          # human-readable reason for BLOCKED / STOP
    history: list         # problem signatures per round
    findings_log: list    # Medium/Low findings (logged, not fixed)
    extra: Any
