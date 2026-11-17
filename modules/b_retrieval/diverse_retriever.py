"""Initial ranking with relevance, low cost, and supported attribute coverage."""

from __future__ import annotations

from itertools import cycle
from typing import Any

from contracts.registry import register
from contracts.schemas import Capabilities, EntityKind, RequestSpec
from modules.b_retrieval.retriever import PRICE_COLUMNS, CandidateRetriever


@register("retriever", "retrieval_diverse")
class DiverseCandidateRetriever(CandidateRetriever):
    capabilities = Capabilities(name="retrieval_diverse", supports_locks=True, supports_expansion=True)

    def _rank_ids(self, spec: RequestSpec, kind: EntityKind, rows: list[dict[str, Any]], k: int) -> list[str]:
        limit = min(k, len(rows))
        if kind == "attraction" or limit == 0:
            return super()._rank_ids(spec, kind, rows, limit)

        relevance = super()._rank_ids(spec, kind, rows, len(rows))
        column = PRICE_COLUMNS[kind]

        def priced(row: dict[str, Any]) -> tuple[int, str]:
            cost = self.db.stay_cost(row, spec.trip.people_number) if kind == "accommodation" else row[column]
            return cost, row["id"]

        by_cost = iter(row["id"] for row in sorted(rows, key=priced))
        by_relevance = iter(relevance)
        attributes = {row["id"]: _attributes(kind, row) for row in rows}
        covered: set[str] = set()
        picked: set[str] = set()
        ordered: list[str] = []
        for queue in cycle(("relevance", "relevance", "cost", "coverage")):
            if len(ordered) == limit:
                break
            entity_id = None
            if queue == "cost":
                entity_id = next((key for key in by_cost if key not in picked), None)
            elif queue == "coverage":
                entity_id = next(
                    (key for key in relevance if key not in picked and attributes[key] - covered), None,
                )
            if entity_id is None:
                entity_id = next(key for key in by_relevance if key not in picked)
            picked.add(entity_id)
            covered.update(attributes[entity_id])
            ordered.append(entity_id)
        return ordered


def _attributes(kind: EntityKind, row: dict[str, Any]) -> set[str]:
    if kind == "restaurant":
        return {tag.strip().casefold() for tag in row["cuisines"].split(",") if tag.strip()}
    if kind == "accommodation":
        return {row["room_type"]}
    hour = row["dep_time"].partition(":")[0]
    return {str(int(hour) % 24 // 6)} if hour.isdigit() and int(hour) <= 24 else set()
