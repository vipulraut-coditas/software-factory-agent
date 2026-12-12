"""Usage logging: one JSON line per model call in run_dir/usage.jsonl."""
from __future__ import annotations

import json
import time
from pathlib import Path


def log_usage(run_dir, agent: str, tokens_in: int, tokens_out: int, seconds: float) -> None:
    if not run_dir:
        return
    p = Path(run_dir)
    p.mkdir(parents=True, exist_ok=True)
    rec = {"ts": round(time.time(), 3), "agent": agent, "tokens_in": tokens_in,
           "tokens_out": tokens_out, "tokens": tokens_in + tokens_out,
           "seconds": round(seconds, 3)}
    with (p / "usage.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(c if isinstance(c, str) else c.get("text", "") for c in content)
    return str(content)


def invoke_logged(llm, messages, agent: str, run_dir=None) -> str:
    """Call the model, log agent/tokens/seconds, return the reply text."""
    t0 = time.time()
    resp = None
    for wait in (0, 30, 60, 120, 120):     # 402/429 from a hosted API usually clears when in-flight calls settle
        if wait:
            time.sleep(wait)
        try:
            resp = llm.invoke(messages)
            break
        except Exception as e:  # noqa: BLE001
            if getattr(e, "status_code", None) not in (402, 429):
                raise
            last = e
    if resp is None:
        raise last
    dt = time.time() - t0
    meta = getattr(resp, "usage_metadata", None) or {}
    tin, tout = meta.get("input_tokens"), meta.get("output_tokens")
    if tin is None:  # some servers only fill response_metadata
        tu = (getattr(resp, "response_metadata", None) or {}).get("token_usage", {})
        tin, tout = tu.get("prompt_tokens", 0), tu.get("completion_tokens", 0)
    text = _text(resp.content)
    if not tin:  # server reported nothing: rough estimate so the log is still useful
        tin = sum(len(_text(m.content)) for m in messages) // 4
        tout = len(text) // 4
    log_usage(run_dir, agent, int(tin or 0), int(tout or 0), dt)
    return text
