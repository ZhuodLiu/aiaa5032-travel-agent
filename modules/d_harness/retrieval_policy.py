"""Matched page budgets for the B retrieval comparisons."""

from __future__ import annotations

from itertools import cycle, islice
from typing import Any, Literal

from contracts.registry import register
from contracts.schemas import Capabilities, ExpansionTarget, NextAction, SolveResult
from modules.d_harness.policy import RulePolicy


@register("policy", "retrieval_comparison")
class RetrievalComparisonPolicy(RulePolicy):
    capabilities = Capabilities(name="retrieval_comparison")

    def __init__(
        self,
        strategy: Literal["fixed", "targeted", "broad"] = "targeted",
        page_size: int = 5,
        pages_per_round: int = 2,
        **kwargs: Any,
    ):
        super().__init__(**kwargs)
        if strategy not in ("fixed", "targeted", "broad"):
            raise ValueError(f"unknown retrieval strategy {strategy!r}")
        if page_size < 1 or pages_per_round < 1:
            raise ValueError("retrieval page limits must be positive")
        self.strategy = strategy
        self.page_size = page_size
        self.pages_per_round = pages_per_round

    def _expansion(self, s: dict[str, Any], sr: SolveResult) -> NextAction | None:
        if self.strategy == "fixed":
            return None

        candidates = s["candidates"]
        broad = self.strategy == "broad"
        if broad:
            order = list(candidates.pools)
            reason = "rotate through open candidate pools"
        else:
            order = list(dict.fromkeys(sr.conflict.pool_keys)) if sr.conflict else []
            reason = sr.conflict.message if sr.conflict else sr.message

        if s["budget"].expansions and candidates.expansions:
            last = candidates.expansions[-1].target.pool_key
            if last in order:
                cursor = order.index(last) + 1
                order = order[cursor:] + order[:cursor]
        open_keys = [key for key in order if key in candidates.pools and not candidates.pools[key].exhausted]
        if not open_keys:
            return None

        targets = [
            ExpansionTarget(
                pool_key=key, reason=reason, hint={"order": "rank" if broad else "price"}, k=self.page_size,
            ).model_dump()
            for key in islice(cycle(open_keys), self.pages_per_round)
        ]
        return NextAction(
            action="call_b_expand",
            reason=f"{self.strategy} expansion",
            params={"targets": targets, "broad": broad},
        )
