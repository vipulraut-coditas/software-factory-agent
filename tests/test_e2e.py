"""Whole graph with a fake model: plan -> baseline -> write_tests -> code -> verify."""
import json

from conftest import CODE, PLAN, llm_rules
from factory.fakes import ScriptedLLM
from factory.runner import run_factory

BAD_CODE = {"edits": [{"op": "patch", "path": "calc.py", "search": "def add(a, b):\n    return a + b\n",
                       "replace": "def add(a, b):\n    return a + b\n\n\ndef multiply(a, b):\n    return 0\n"}], "notes": "wrong"}


def test_full_run_passes_and_exports_patch(sample_src, tmp_path, settings):
    llm = ScriptedLLM(llm_rules())
    out = run_factory(PLAN["request"], str(sample_src), llm, settings, run_dir=str(tmp_path / "run"))
    assert out["verdict"] == "PASS", out.get("message")
    rd = tmp_path / "run"
    for f in ("plan.json", "baseline.json", "qa_tests.json", "usage.jsonl", "final.patch", "summary.json",
              "round_1/report.md"):
        assert (rd / f).exists(), f
    assert "multiply" in (rd / "final.patch").read_text()
    assert "multiply" not in (sample_src / "calc.py").read_text()       # original untouched
    assert (rd / "work").is_dir() and rd not in (rd / "work").parents[1:]  # run_dir is outside the repo copy


def test_fix_loop_recovers_after_failed_round(sample_src, tmp_path, settings):
    good_fix = {"edits": [{"op": "patch", "path": "calc.py", "search": "def multiply(a, b):\n    return 0\n",
                           "replace": "def multiply(a, b):\n    return a * b\n"}], "notes": "fixed"}
    llm = ScriptedLLM(llm_rules(code=[BAD_CODE, good_fix]))
    out = run_factory(PLAN["request"], str(sample_src), llm, settings, run_dir=str(tmp_path / "run"))
    assert out["verdict"] == "PASS" and out["round"] == 2
    assert json.loads((tmp_path / "run" / "round_1" / "report.json").read_text())["verdict"] == "FAIL"


def test_gives_up_when_coder_cannot_fix(sample_src, tmp_path, settings):
    llm = ScriptedLLM(llm_rules(code=[BAD_CODE, {"edits": [{"op": "patch", "path": "calc.py", "search": "return 0\n", "replace": "return 0  # x\n"}]}]))
    out = run_factory(PLAN["request"], str(sample_src), llm, settings, run_dir=str(tmp_path / "run"))
    assert out["verdict"] == "STOP"


def test_planner_failure_is_blocked_not_a_crash(sample_src, tmp_path, settings):
    bad_plan = {**PLAN, "tasks": [{"id": "T1", "title": "x", "files": ["ghost.py"], "criteria": ["AC1"]}]}
    llm = ScriptedLLM(llm_rules(plan=bad_plan))
    out = run_factory("x", str(sample_src), llm, settings, run_dir=str(tmp_path / "run"))
    assert out["verdict"] == "BLOCKED" and "ghost.py" in out["message"]


def test_greenfield_empty_repo(tmp_path, settings):
    empty = tmp_path / "empty"
    empty.mkdir()
    plan = {"request": "hello", "criteria": [{"id": "AC1", "text": "greet('Bob') returns 'Hello, Bob!'"}],
            "tasks": [{"id": "T1", "title": "greet", "new_files": ["greeter.py"], "criteria": ["AC1"]}]}
    tests = {"files": [{"path": "tests/test_greeter.py",
                        "content": "from greeter import greet\n\n\ndef test_ac1_greet():\n    assert greet('Bob') == 'Hello, Bob!'\n"}],
             "tests": [{"criterion": "AC1", "name": "test_ac1_greet"}]}
    code = {"edits": [{"op": "create", "path": "greeter.py", "content": "def greet(name):\n    return f'Hello, {name}!'\n"}]}
    llm = ScriptedLLM(llm_rules(plan=plan, tests=tests, code=code))
    out = run_factory("hello", str(empty), llm, settings, run_dir=str(tmp_path / "run"))
    assert out["verdict"] == "PASS", out.get("message")
