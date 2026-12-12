import json

import pytest

from factory.fakes import ScriptedLLM
from factory.models import Edit, Plan, TestPlan
from factory.plan_check import check_plan
from factory.repo_map import build_repo_map
from factory.safety import path_problem
from factory.coder import apply_edits
from factory.structured import StructuredError, ask_json, extract_json
from conftest import PLAN


# ---- structured output
def test_extract_json_variants():
    assert extract_json('<think>hmm {"x":0}</think>```json\n{"a": 1,}\n```') == {"a": 1}
    assert extract_json('Sure! Here you go: {"a": {"b": "}"}} thanks') == {"a": {"b": "}"}}
    with pytest.raises(ValueError):
        extract_json("no json here")


def test_ask_json_retries_then_succeeds(run_dir):
    llm = ScriptedLLM([("sys", ["garbage", '{"files": [{"path": "a.py"}]}', {"files": [{"path": "a.py", "content": "x"}], "tests": []}])])
    tp = ask_json(llm, "p", "sys", TestPlan, agent="t", run_dir=run_dir)
    assert tp.files[0].path == "a.py"
    lines = (run_dir / "usage.jsonl").read_text().splitlines()
    assert len(lines) == 3 and json.loads(lines[0])["agent"] == "t"


def test_ask_json_gives_up_after_two_retries(run_dir):
    with pytest.raises(StructuredError):
        ask_json(ScriptedLLM([("sys", "nope")]), "p", "sys", Plan, agent="t", run_dir=run_dir)
    assert len((run_dir / "usage.jsonl").read_text().splitlines()) == 3


# ---- plan check
FILES = {"calc.py", "tests/test_calc.py"}


def test_plan_check_good_plan():
    assert check_plan(Plan.model_validate(PLAN), FILES) == []


def test_plan_check_bad_plan():
    bad = json.loads(json.dumps(PLAN))
    bad["criteria"].append({"id": "AC1", "text": "dup"})           # duplicate id
    bad["criteria"].append({"id": "AC3", "text": "uncovered"})     # no task covers it
    bad["tasks"][0]["files"] = ["ghost.py"]                         # does not exist
    bad["tasks"][0]["depends_on"] = ["T9"]                          # not an earlier task
    errs = " | ".join(check_plan(Plan.model_validate(bad), FILES))
    for needle in ("duplicate criterion id AC1", "AC3 is not covered", "ghost.py", "T9"):
        assert needle in errs


def test_plan_check_limits():
    big = json.loads(json.dumps(PLAN))
    big["criteria"] = [{"id": f"AC{i}", "text": "x"} for i in range(9)]
    big["tasks"] = [{"id": f"T{i}", "title": "t", "criteria": [f"AC{i}"]} for i in range(7)]
    errs = " | ".join(check_plan(Plan.model_validate(big), FILES))
    assert "at most 8" in errs and "at most 6" in errs


# ---- repo map / safety
def test_repo_map_lists_symbols_and_hides_secrets(sample_src, tmp_path):
    from factory.gitutil import prepare_workcopy
    (sample_src / ".env").write_text("SECRET=1")
    (sample_src / "api.py").write_text("@app.get('/items')\ndef list_items(): ...\nclass Item: ...\n")
    repo = prepare_workcopy(sample_src, tmp_path / "w2")
    m = build_repo_map(repo)
    assert "add()" in m and "get /items" in m and "class Item" in m and "SECRET" not in m and ".env" not in m
    assert len(m) <= 12000


@pytest.mark.parametrize("p", ["../x.py", "/etc/passwd", "C:/x.py", ".env", ".git/config", "a/../../b"])
def test_path_problem_rejects(p, tmp_path):
    assert path_problem(tmp_path, p)


def test_apply_edits_guards(sample_repo):
    prot = {"tests/test_calc.py"}
    bad = [Edit(path="tests/test_calc.py", op="overwrite", content="x"),
           Edit(path="calc.py", op="patch", search="not there", replace="y"),
           Edit(path="../evil.py", op="create", content="x"),
           Edit(path="calc.py", op="create", content="x")]
    assert len(apply_edits(sample_repo, bad, prot)) == 4
    assert (sample_repo / "calc.py").read_text().startswith("def add")   # nothing written
