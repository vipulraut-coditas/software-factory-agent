import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from factory.config import Settings  # noqa: E402
from factory.fakes import ScriptedLLM  # noqa: E402
from factory.gitutil import prepare_workcopy  # noqa: E402

CALC = "def add(a, b):\n    return a + b\n"
CALC_TEST = ("from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n\n\n"
             "def test_add_negative():\n    assert add(-1, -2) == -3\n")
MULT_IMPL = "\n\ndef multiply(a, b):\n    return a * b\n"
NEW_TEST = ("from calc import multiply\n\n\ndef test_ac1_multiply_two_numbers():\n    assert multiply(3, 4) == 12\n\n\n"
            "def test_ac2_multiply_by_zero():\n    assert multiply(5, 0) == 0\n")

PLAN = {
    "request": "Add multiply(a, b) to calc.py",
    "criteria": [{"id": "AC1", "text": "multiply(3, 4) returns 12"},
                 {"id": "AC2", "text": "multiply(5, 0) returns 0"}],
    "tasks": [{"id": "T1", "title": "add multiply", "files": ["calc.py"], "new_files": [],
               "criteria": ["AC1", "AC2"], "depends_on": []}],
    "allowed_test_changes": [], "assumptions": ["integers only"],
}
TESTS = {"files": [{"path": "tests/test_multiply.py", "content": NEW_TEST}],
         "tests": [{"criterion": "AC1", "name": "test_ac1_multiply_two_numbers"},
                   {"criterion": "AC2", "name": "test_ac2_multiply_by_zero"}], "assumptions": []}
CODE = {"edits": [{"op": "patch", "path": "calc.py", "search": "def add(a, b):\n    return a + b\n",
                   "replace": "def add(a, b):\n    return a + b\n" + MULT_IMPL}], "notes": "added multiply"}
NO_FINDINGS = {"findings": []}


def llm_rules(plan=PLAN, tests=TESTS, code=CODE, review=NO_FINDINGS):
    return [("Choose which files you must read", {"files": ["calc.py", "tests/test_calc.py"]}),
            ("Nobody will answer questions", plan),
            ("senior QA engineer", tests),
            ("senior software engineer implementing", code),
            ("senior QA reviewer", review)]


@pytest.fixture
def settings():
    return Settings(test_timeout=120, max_rounds=3)


@pytest.fixture
def sample_src(tmp_path):
    """Tiny sample project as a plain folder."""
    d = tmp_path / "sample"
    (d / "tests").mkdir(parents=True)
    (d / "calc.py").write_text(CALC)
    (d / "tests" / "test_calc.py").write_text(CALC_TEST)
    return d


@pytest.fixture
def sample_repo(sample_src, tmp_path):
    """Working copy as a git repo with one commit (what the agents operate on)."""
    return prepare_workcopy(sample_src, tmp_path / "work")


@pytest.fixture
def run_dir(tmp_path):
    d = tmp_path / "run"
    d.mkdir()
    return d


def make_state(repo, run_dir, **kw):
    from factory.gitutil import head_commit
    from factory.testrun import detect_commands
    cmd, glob = detect_commands(repo, run_dir)
    st = {"request": PLAN["request"], "repo_path": str(repo), "test_cmd": cmd, "junit_glob": glob,
          "run_dir": str(run_dir), "plan": PLAN, "qa_result": {"files": [], "tests": TESTS["tests"]},
          "round": 0, "verdict": "", "fix_list": [], "history": [], "baseline_commit": head_commit(repo)}
    st.update(kw)
    return st


def write_baseline(repo, run_dir, st):
    from factory.qa import make_baseline
    from factory.config import Settings
    out = make_baseline(Settings(test_timeout=120))(st)
    assert out.get("verdict") != "BLOCKED", out
    return out
