"""Settings. Everything comes from environment variables (or a .env file) so
the agent can run unattended against any OpenAI-compatible open-model server
(Ollama, vLLM, LM Studio, llama.cpp server, TGI, ...)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def load_dotenv(path: str | Path = ".env") -> None:
    p = Path(path)
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


@dataclass
class Settings:
    base_url: str = "http://localhost:11434/v1"  # Ollama default
    api_key: str = "not-needed"
    model: str = "qwen2.5-coder:32b"
    timeout: float = 300.0          # seconds per model call
    test_timeout: int = 600         # seconds per test run
    max_rounds: int = 3             # code -> verify rounds
    max_json_retries: int = 2


def load_settings() -> Settings:
    load_dotenv()
    s = Settings()
    s.base_url = os.getenv("FACTORY_BASE_URL", s.base_url)
    # API key: read from the env var named by FACTORY_API_KEY_ENV (default
    # FACTORY_API_KEY). Local servers usually accept any value.
    key_env = os.getenv("FACTORY_API_KEY_ENV", "FACTORY_API_KEY")
    s.api_key = os.getenv(key_env, s.api_key)
    s.model = os.getenv("FACTORY_MODEL", s.model)
    s.timeout = float(os.getenv("FACTORY_TIMEOUT", s.timeout))
    s.test_timeout = int(os.getenv("FACTORY_TEST_TIMEOUT", s.test_timeout))
    s.max_rounds = int(os.getenv("FACTORY_MAX_ROUNDS", s.max_rounds))
    return s


def parallel_workers() -> int:
    """How many model-backed agents may work at the same time (the shared GPUs like 1-2; default 2)."""
    import os
    try:
        return max(1, min(4, int(os.getenv("FACTORY_PARALLEL", "2"))))
    except ValueError:
        return 2
