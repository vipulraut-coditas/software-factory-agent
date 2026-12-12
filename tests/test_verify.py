"""verify node on a tiny sample repo: feature missing / built / test weakened / broken code."""
import json

from conftest import CALC, MULT_IMPL, NEW_TEST, NO_FINDINGS, make_state, write_baseline
from factory.fakes import ScriptedLLM
from factory.verify import make_verify


def setup(repo, run_dir):
    st = make_state(repo, run_dir)
    write_baseline(repo, run_dir, st)
    (repo / "tests" / "test_multiply.py").write_text(NEW_TEST)    # QA tests, written before code
    st["qa_result"]["files"] = ["tests/test_multiply.py"]
    return st


def run(st, settings, review=NO_FINDINGS):
    return make_verify(ScriptedLLM([("senior QA reviewer", review)]), settings)(st)


def test_feature_missing_fails(sample_repo, run_dir, settings):
    st = setup(sample_repo, run_dir)
    out = run(st, settings)
    assert out["verdict"] == "FAIL"
    assert any("test_multiply" in p for p in out["fix_list"])
    assert not any("disappeared" in p for p in out["fix_list"])
    assert any("criterion AC1" in p for p in out["fix_list"])
    assert (run_dir / "round_1" / "report.md").exists()


def test_feature_built_passes(sample_repo, run_dir, settings):
    st = setup(sample_repo, run_dir)
    (sample_repo / "calc.py").write_text(CALC + MULT_IMPL)
    out = run(st, settings)
    assert out["verdict"] == "PASS", out
    assert out["fix_list"] == []


def test_weakened_test_fails_even_when_everything_passes(sample_repo, run_dir, settings):
    st = setup(sample_repo, run_dir)
    (sample_repo / "calc.py").write_text(CALC + MULT_IMPL)
    t = sample_repo / "tests" / "test_calc.py"
    t.write_text("from calc import add\n\n\ndef test_add():\n    assert True\n")   # removes asserts + a test
    out = run(st, settings)
    assert out["verdict"] == "FAIL"
    txt = "\n".join(out["fix_list"])
    assert "weakened" in txt and "old test disappeared" in txt


def test_allowed_test_change_is_not_flagged(sample_repo, run_dir, settings):
    st = setup(sample_repo, run_dir)
    st["plan"] = {**st["plan"], "allowed_test_changes": ["tests/test_calc.py"]}
    (sample_repo / "calc.py").write_text(CALC + MULT_IMPL)
    t = sample_repo / "tests" / "test_calc.py"
    t.write_text(t.read_text().replace("    assert add(-1, -2) == -3", "    assert add(-1, -2) == -3  # ok"))
    assert "weakened" not in "\n".join(run(st, settings).get("fix_list", []))


def test_broken_code_fails(sample_repo, run_dir, settings):
    st = setup(sample_repo, run_dir)
    (sample_repo / "calc.py").write_text("def add(a, b:\n    return a +\n")
    out = run(st, settings)
    assert out["verdict"] in ("FAIL", "BLOCKED")
    assert out["verdict"] != "PASS"


def test_critical_finding_blocks_pass_and_medium_is_only_logged(sample_repo, run_dir, settings):
    st = setup(sample_repo, run_dir)
    (sample_repo / "calc.py").write_text(CALC + MULT_IMPL)
    review = {"findings": [
        {"severity": "High", "title": "no type check", "file": "calc.py", "line": 7, "input": "multiply('a', 2)",
         "expected": "TypeError", "actual": "'aa'"},
        {"severity": "Medium", "title": "naming", "file": "calc.py", "line": 1}]}
    out = run(st, settings, review)
    assert out["verdict"] == "FAIL" and len(out["fix_list"]) == 1 and "multiply('a', 2)" in out["fix_list"][0]
    assert [f["title"] for f in out["findings_log"]] == ["naming"]


def test_stop_when_same_problems_repeat_and_after_max_rounds(sample_repo, run_dir, settings):
    st = setup(sample_repo, run_dir)
    r1 = run(st, settings)
    assert r1["verdict"] == "FAIL"
    st.update(r1)
    r2 = run(st, settings)
    assert r2["verdict"] == "STOP" and "repeated" in r2["message"]
    st.update({"history": [], "round": 2})
    assert run(st, settings)["verdict"] == "STOP"      # round 3 >= max_rounds


def test_blocked_when_tests_cannot_run(sample_repo, run_dir, settings):
    st = setup(sample_repo, run_dir)
    st["test_cmd"] = "python -c \"print('no junit')\""
    assert run(st, settings)["verdict"] == "BLOCKED"
