"""ScriptedLLM: a fake chat model for tests and offline demos. Replies are chosen by a
substring of the system prompt; each reply is a string, dict (JSON-encoded) or callable(messages)."""
from __future__ import annotations

import json

from langchain_core.messages import AIMessage


class ScriptedLLM:
    def __init__(self, rules):
        self.rules = rules          # list of (system_substring, reply or [replies] or callable)
        self.calls = []
        self._n = {}

    def invoke(self, messages, *a, **k):
        system = messages[0].content
        self.calls.append(system[:60])
        for i, (key, reply) in enumerate(self.rules):
            if key in system:
                if isinstance(reply, list):
                    n = self._n.get(i, 0)
                    self._n[i] = n + 1
                    reply = reply[min(n, len(reply) - 1)]
                if callable(reply):
                    reply = reply(messages)
                text = reply if isinstance(reply, str) else json.dumps(reply)
                return AIMessage(content=text, usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15})
        raise AssertionError(f"no scripted reply for system prompt: {system[:80]!r}")
