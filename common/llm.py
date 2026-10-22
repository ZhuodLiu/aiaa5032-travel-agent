"""One LLM client for the whole team: OpenAI-compatible, so the same code talks
to a local Ollama/vLLM Qwen, an OpenAI model, or a university endpoint.

* Disk cache keyed by (model, messages, params): repeated runs are free and
  deterministic at temperature 0.
* Every call is counted (calls, tokens, estimated USD) so experiment cost is
  comparable across configurations. The harness reads ``client.stats``.

Configure via environment or constructor:
    LLM_MODEL=qwen3:8b LLM_BASE_URL=http://localhost:11434/v1 LLM_API_KEY=ollama
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CACHE = ROOT / ".cache" / "llm"


@dataclass
class LLMStats:
    calls: int = 0
    cached: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    latency_s: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass
class LLMResponse:
    text: str
    prompt_tokens: int
    completion_tokens: int
    cached: bool
    model: str
    latency_s: float
    raw: Any = field(default=None, repr=False)

    def json(self) -> Any:
        """Parse a JSON object out of the reply, tolerating ```json fences."""
        s = self.text.strip()
        if s.startswith("```"):
            s = s.split("\n", 1)[1] if "\n" in s else s[3:]
            s = s.rsplit("```", 1)[0]
            if s.startswith("json"):
                s = s[4:]
        return json.loads(s)


class LLMClient:
    def __init__(
        self,
        model: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        cache_dir: str | Path | None = DEFAULT_CACHE,
        price_per_mtok: tuple[float, float] = (0.0, 0.0),  # (input, output) USD per million tokens
        temperature: float = 0.0,
        max_retries: int = 2,
    ):
        self.model = model or os.environ.get("LLM_MODEL", "qwen3:8b")
        self.base_url = base_url or os.environ.get("LLM_BASE_URL", "http://localhost:11434/v1")
        self.api_key = api_key or os.environ.get("LLM_API_KEY", "ollama")
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.price = price_per_mtok
        self.temperature = temperature
        self.max_retries = max_retries
        self.stats = LLMStats()
        self._client = None

    @classmethod
    def from_config(cls, cfg: dict[str, Any] | None) -> LLMClient:
        cfg = dict(cfg or {})
        price = tuple(cfg.pop("price_per_mtok", (0.0, 0.0)))
        return cls(price_per_mtok=price, **cfg)  # type: ignore[arg-type]

    # ------------------------------------------------------------------
    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        json_mode: bool = False,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tag: str = "",
    ) -> LLMResponse:
        params: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature if temperature is None else temperature,
        }
        if max_tokens:
            params["max_tokens"] = max_tokens
        if json_mode:
            params["response_format"] = {"type": "json_object"}

        key = self._cache_key(params)
        cached = self._cache_get(key)
        if cached is not None:
            self.stats.calls += 1
            self.stats.cached += 1
            return LLMResponse(cached=True, model=self.model, latency_s=0.0, **cached)

        t0 = time.time()
        raw = self._call(params)
        latency = time.time() - t0
        usage = getattr(raw, "usage", None)
        pt = int(getattr(usage, "prompt_tokens", 0) or 0)
        ct = int(getattr(usage, "completion_tokens", 0) or 0)
        text = raw.choices[0].message.content or ""

        self.stats.calls += 1
        self.stats.prompt_tokens += pt
        self.stats.completion_tokens += ct
        self.stats.cost_usd += (pt * self.price[0] + ct * self.price[1]) / 1e6
        self.stats.latency_s += latency

        payload = {"text": text, "prompt_tokens": pt, "completion_tokens": ct}
        self._cache_put(key, payload | {"tag": tag})
        return LLMResponse(cached=False, model=self.model, latency_s=latency, raw=raw, **payload)

    # ------------------------------------------------------------------
    def _call(self, params: dict[str, Any]) -> Any:
        if self._client is None:
            from openai import OpenAI  # imported lazily so the package is optional at import time

            self._client = OpenAI(base_url=self.base_url, api_key=self.api_key, max_retries=self.max_retries)
        return self._client.chat.completions.create(**params)

    def _cache_key(self, params: dict[str, Any]) -> str:
        blob = json.dumps(params, sort_keys=True, ensure_ascii=False).encode()
        return hashlib.sha256(blob).hexdigest()

    def _cache_get(self, key: str) -> dict[str, Any] | None:
        if not self.cache_dir:
            return None
        p = self.cache_dir / f"{key}.json"
        if not p.exists():
            return None
        d = json.loads(p.read_text())
        d.pop("tag", None)
        return d

    def _cache_put(self, key: str, payload: dict[str, Any]) -> None:
        if not self.cache_dir:
            return
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        (self.cache_dir / f"{key}.json").write_text(json.dumps(payload, ensure_ascii=False))
