from __future__ import annotations

import os

from langchain_openai import ChatOpenAI

from .config import Settings, load_settings


def build_llm(settings: Settings | None = None) -> ChatOpenAI:
    """Chat model for an OpenAI-compatible open-model server. Temperature 0,
    bounded timeout. No tool calling or JSON mode is required of the server."""
    s = settings or load_settings()
    return ChatOpenAI(
        base_url=s.base_url,
        api_key=s.api_key,
        model=s.model,
        temperature=0,
        timeout=s.timeout,
        max_retries=6,
        max_tokens=int(os.getenv("FACTORY_MAX_TOKENS", "12000")),
    )
