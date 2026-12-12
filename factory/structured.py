"""ask_json: structured output from open models WITHOUT tool calling.

The JSON schema goes into the prompt; the reply is parsed leniently (code
fences, <think> blocks, prose around the JSON, trailing commas), validated with
Pydantic, and on any error the error is sent back for up to `retries` retries.
"""
from __future__ import annotations

import json
import re
from typing import Callable, Type, TypeVar

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, ValidationError

from .usage import invoke_logged

T = TypeVar("T", bound=BaseModel)


class StructuredError(RuntimeError):
    pass


def _loads(s: str):
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return json.loads(re.sub(r",\s*([}\]])", r"\1", s))  # trailing commas


def extract_json(text: str):
    """Return the first JSON object found in `text`, or raise ValueError."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I)
    cands = [m.strip() for m in re.findall(r"```(?:json|JSON)?\s*(.*?)```", text, flags=re.S)]
    cands.append(text.strip())
    dec = json.JSONDecoder()
    for c in cands:
        try:
            v = _loads(c)
            if isinstance(v, dict):
                return v
        except (json.JSONDecodeError, ValueError):
            pass
        for m in list(re.finditer(r"\{", c))[:40]:
            try:
                v, _ = dec.raw_decode(c[m.start():])
            except json.JSONDecodeError:
                continue
            if isinstance(v, dict):
                return v
    raise ValueError("no JSON object found in the reply")


def ask_json(llm, prompt: str, system: str, model_cls: Type[T], *, agent: str = "llm",
             run_dir=None, retries: int = 2,
             check: Callable[[T], list[str]] | None = None) -> T:
    """Ask for JSON matching `model_cls`. `check` may return extra validation
    errors (strings) which are fed back like parse errors."""
    schema = json.dumps(model_cls.model_json_schema(), indent=1)
    full_system = (system.strip() + "\n\nReply with ONE JSON object only, no prose, "
                   "no markdown. It must match this JSON schema:\n" + schema)
    messages = [SystemMessage(content=full_system), HumanMessage(content=prompt)]
    last_err = ""
    for attempt in range(retries + 1):
        raw = invoke_logged(llm, messages, f"{agent}" + (f".retry{attempt}" if attempt else ""), run_dir)
        try:
            obj = model_cls.model_validate(extract_json(raw))
            errs = check(obj) if check else []
            if not errs:
                return obj
            last_err = "\n".join(f"- {e}" for e in errs)
        except ValidationError as e:
            last_err = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()[:8])
        except ValueError as e:
            last_err = str(e)
        if run_dir:
            try:
                from pathlib import Path as _P
                _P(run_dir).mkdir(parents=True, exist_ok=True)
                with (_P(run_dir) / "rejected_replies.log").open("a", encoding="utf-8") as _f:
                    _f.write(f"=== {agent} attempt {attempt}: {last_err}\n{raw[:4000]}\n\n")
            except OSError:
                pass
        messages += [AIMessage(content=raw[:6000]),
                     HumanMessage(content=f"Your reply was rejected:\n{last_err}\n"
                                          "Fix it and reply again with ONE corrected JSON object only.")]
    raise StructuredError(f"{agent}: no valid JSON after {retries + 1} tries. Last error: {last_err}")
