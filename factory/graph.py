"""LangGraph workflow: plan -> baseline -> write_tests -> code -> verify (-> code on FAIL)."""
from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from .coder import make_coder
from .events import emit
from .config import Settings, load_settings
from .planner import make_planner
from .qa import make_baseline, make_write_tests
from .state import FactoryState
from .verify import make_verify


def _stop_if_blocked(next_node: str):
    def route(state: dict) -> str:
        return END if state.get("verdict") in ("BLOCKED", "STOP") else next_node
    return route


def route_after_verify(state: dict) -> str:
    return "code" if state.get("verdict") == "FAIL" else END   # PASS, BLOCKED, STOP end the run


STAGES = ["plan", "baseline", "write_tests", "code", "verify", "ship"]
NOW = {"plan": "Planning the change", "baseline": "Running the existing tests",
       "write_tests": "QA agent writing tests", "code": "Coding agent writing the change",
       "verify": "Independent review + test gate", "ship": "Checking and pushing"}


def _report(name: str, fn, reporter):
    """Wrap a node so the reporter sees stage changes. Reporting can never break a node."""
    def node(state: dict) -> dict:
        reporter.set_stage(name, NOW[name])
        emit(state.get("run_dir"), "stage_start", stage=name, now=NOW[name], round=state.get("round", 0))
        try:
            out = fn(state)
        except Exception as e:
            emit(state.get("run_dir"), "stage_end", stage=name, status="error", detail=f"{type(e).__name__}: {str(e)[:300]}")
            raise
        v = out.get("verdict") or ""
        emit(state.get("run_dir"), "stage_end", stage=name,
             status={"BLOCKED": "blocked", "STOP": "stopped", "FAIL": "rework"}.get(v, "done"),
             verdict=v, detail=(out.get("message") or "")[:300], round=out.get("round", state.get("round", 0)))
        try:
            if name == "verify":
                import json
                from pathlib import Path
                rps = sorted(Path(state["run_dir"]).glob("round_*/report.json"),
                             key=lambda q: q.stat().st_mtime)
                t = json.loads(rps[-1].read_text(encoding="utf-8")).get("tests", {})
                reporter.update(tests=(t.get("passed", 0), max(t.get("total", 0) - t.get("passed", 0), 0)))
            if out.get("verdict") == "BLOCKED":
                reporter.update(status="blocked", now=(out.get("message") or "blocked")[:200])
        except Exception:
            pass
        return out
    return node


def build_graph(llm, settings: Settings | None = None, reporter=None):
    settings = settings or load_settings()
    if reporter is None:
        from .reporter import NullReporter
        reporter = NullReporter()
    g = StateGraph(FactoryState)
    g.add_node("plan", _report("plan", make_planner(llm), reporter))
    g.add_node("baseline", _report("baseline", make_baseline(settings), reporter))
    g.add_node("write_tests", _report("write_tests", make_write_tests(llm, settings), reporter))
    g.add_node("code", _report("code", make_coder(llm, reporter), reporter))
    g.add_node("verify", _report("verify", make_verify(llm, settings), reporter))
    g.add_edge(START, "plan")
    g.add_conditional_edges("plan", _stop_if_blocked("baseline"), ["baseline", END])
    g.add_conditional_edges("baseline", _stop_if_blocked("write_tests"), ["write_tests", END])
    g.add_conditional_edges("write_tests", _stop_if_blocked("code"), ["code", END])
    g.add_edge("code", "verify")
    g.add_conditional_edges("verify", route_after_verify, ["code", END])
    return g.compile()
