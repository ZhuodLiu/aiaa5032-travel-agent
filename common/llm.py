"""One LLM client for the whole team: OpenAI-compatible, so the same code talks
to a local Ollama/vLLM Qwen, an OpenAI model, or a university endpoint.

* Disk cache keyed by (model, messages, params): repeated runs are free and
  deterministic at temperature 0.
* Every call is counted (calls, tokens, estimated USD) so experiment cost is
  comparable across configurations. The harness reads ``client.stats``.

Configure via environment, a git-ignored ``.env`` at the repo root (see
``.env.example``), or the constructor:
    LLM_MODEL=qwen3-8b LLM_BASE_URL=http://127.0.0.1:18000/v1 LLM_API_KEY=...
    LLM_EXTRA_BODY='{"chat_template_kwargs": {"enable_thinking": false}}'   # vLLM + Qwen3: no thinking
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CACHE = ROOT / ".cache" / "llm"


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Minimal KEY=VALUE loader; existing environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


load_dotenv()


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
        """Parse a JSON object out of the reply, tolerating ```json fences and
        prose around the object."""
        s = self.text.strip()
        if s.startswith("```"):
            s = s.split("\n", 1)[1] if "\n" in s else s[3:]
            s = s.rsplit("```", 1)[0]
            if s.startswith("json"):
                s = s[4:]
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            start, end = s.find("{"), s.rfind("}")
            if start == -1 or end <= start:
                raise
            return json.loads(s[start : end + 1])


THINK = re.compile(r"<think>.*?</think>", re.S)


def strip_think(text: str) -> str:
    """Qwen3-style models may prefix answers with a <think>...</think> block."""
    return THINK.sub("", text).strip()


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
        extra_body: dict[str, Any] | None = None,  # provider-specific request fields
    ):
        self.model = model or os.environ.get("LLM_MODEL", "qwen3:8b")
        self.base_url = base_url or os.environ.get("LLM_BASE_URL", "http://localhost:11434/v1")
        self.api_key = api_key or os.environ.get("LLM_API_KEY", "ollama")
        env_extra = os.environ.get("LLM_EXTRA_BODY")
        self.extra_body = extra_body if extra_body is not None else (json.loads(env_extra) if env_extra else None)
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.price = price_per_mtok
        self.temperature = temperature
        self.max_retries = max_retries
        self.cache_salt = ""  # set per repeat so repeated runs do not replay the same cached answers
        self.stats = LLMStats()
        self._meters: ContextVar[tuple[LLMStats, ...]] = ContextVar("llm_usage_meters", default=())
        self._client = None

    @contextmanager
    def measure_usage(self) -> Iterator[LLMStats]:
        """Count requests made in this execution context, even when sessions share this client."""
        usage = LLMStats()
        token = self._meters.set((*self._meters.get(), usage))
        try:
            yield usage
        finally:
            self._meters.reset(token)

    def _record_usage(self, *, cached: bool = False, prompt_tokens: int = 0,
                      completion_tokens: int = 0, latency_s: float = 0.0) -> None:
        cost = (prompt_tokens * self.price[0] + completion_tokens * self.price[1]) / 1e6
        for stats in (self.stats, *self._meters.get()):
            stats.calls += 1
            stats.cached += int(cached)
            stats.prompt_tokens += prompt_tokens
            stats.completion_tokens += completion_tokens
            stats.cost_usd += cost
            stats.latency_s += latency_s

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
        extra_body: dict[str, Any] | None = None,  # per-call override, merged over the client's extra_body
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
        merged = {**(self.extra_body or {}), **(extra_body or {})}
        if merged:
            params["extra_body"] = merged

        key = self._cache_key(params)
        cached = self._cache_get(key)
        if cached is not None:
            self._record_usage(cached=True)
            return LLMResponse(cached=True, model=self.model, latency_s=0.0, **cached)

        t0 = time.time()
        raw = self._call(params)
        latency = time.time() - t0
        usage = getattr(raw, "usage", None)
        pt = int(getattr(usage, "prompt_tokens", 0) or 0)
        ct = int(getattr(usage, "completion_tokens", 0) or 0)
        text = strip_think(raw.choices[0].message.content or "")

        self._record_usage(prompt_tokens=pt, completion_tokens=ct, latency_s=latency)

        payload = {"text": text, "prompt_tokens": pt, "completion_tokens": ct}
        self._cache_put(key, payload | {"tag": tag})
        return LLMResponse(cached=False, model=self.model, latency_s=latency, raw=raw, **payload)

    # ------------------------------------------------------------------
    def _call(self, params: dict[str, Any]) -> Any:
        if self._client is None:
            from openai import OpenAI  # imported lazily so the package is optional at import time

            kwargs: dict[str, Any] = {}
            if urlparse(self.base_url).hostname in ("localhost", "127.0.0.1", "::1"):
                import httpx  # an SSH tunnel on this machine must not go through HTTP(S)_PROXY

                kwargs["http_client"] = httpx.Client(trust_env=False, timeout=600)
            self._client = OpenAI(base_url=self.base_url, api_key=self.api_key, max_retries=self.max_retries,
                                  **kwargs)
        return self._client.chat.completions.create(**params)

    def _cache_key(self, params: dict[str, Any]) -> str:
        blob = json.dumps({**params, "salt": self.cache_salt}, sort_keys=True, ensure_ascii=False).encode()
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


class ScriptedLLMClient(LLMClient):
    """Test double with the real client's bookkeeping: replies come from a list
    (consumed in order) or from a function of the messages. Never touches the
    network or the disk cache. ``prompts`` records every request."""

    def __init__(self, replies: list[str] | Callable[[list[dict[str, str]]], str], **kwargs: Any):
        super().__init__(model="scripted", base_url="none", api_key="none", cache_dir=None, **kwargs)
        self.replies = replies
        self.prompts: list[list[dict[str, str]]] = []
        self.requests: list[dict[str, Any]] = []  # full request parameters, for assertions

    def _call(self, params: dict[str, Any]) -> Any:
        messages = params["messages"]
        self.prompts.append(messages)
        self.requests.append(params)
        if callable(self.replies):
            text = self.replies(messages)
        elif self.replies:
            text = self.replies.pop(0)
        else:
            raise RuntimeError("ScriptedLLMClient ran out of replies")
        n_in = sum(len(m["content"]) for m in messages) // 4
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
                               usage=SimpleNamespace(prompt_tokens=n_in, completion_tokens=len(text) // 4))
