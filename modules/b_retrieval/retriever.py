"""Single-destination candidate retrieval over the TravelPlanner database."""

from __future__ import annotations

import json
from operator import itemgetter
from time import perf_counter
from typing import Any

from common import rules
from common.db import TravelDB
from contracts.registry import register
from contracts.schemas import (
    CandidatePool,
    CandidateSet,
    Capabilities,
    EntityKind,
    ExpansionRecord,
    ExpansionTarget,
    RequestSpec,
)

PRICE_COLUMNS = {"flight": "price", "restaurant": "avg_cost", "accommodation": "price"}


@register("retriever", "retrieval_mvp")
class CandidateRetriever:
    capabilities = Capabilities(name="retrieval_mvp", supports_locks=True, supports_expansion=True)

    def __init__(self, db: TravelDB, enable_cache: bool = True, **_: Any):
        self.db = db
        self.enable_cache = bool(enable_cache)
        self._pool_cache: dict[tuple[Any, ...], tuple[EntityKind, list[str], list[dict[str, Any]]]] = {}
        self.stats: dict[str, Any] = self._empty_stats()

    @staticmethod
    def _empty_stats() -> dict[str, Any]:
        return {
            "cache_hits": 0,
            "cache_misses": 0,
            "retrieve_calls": 0,
            "expand_calls": 0,
            "retrieve_ms": 0.0,
            "expand_ms": 0.0,
        }

    def reset_stats(self) -> None:
        self.stats = self._empty_stats()

    def clear_cache(self) -> None:
        self._pool_cache.clear()

    def _rank_ids(self, spec: RequestSpec, kind: EntityKind, rows: list[dict[str, Any]], k: int) -> list[str]:
        return _initial_ids(spec, kind, rows, k)

    def retrieve(self, spec: RequestSpec, k: int) -> CandidateSet:
        t0 = perf_counter()
        keys = _pool_keys(spec)
        locked = _locked_ids(spec)
        pools = {}
        for key in keys:
            pool, rows = self._eligible_pool(spec, key)
            ids = self._rank_ids(spec, pool.kind, rows, max(0, k))
            _set_ids(pool, ids, rows, locked)
            pools[key] = pool
        self.stats["retrieve_calls"] += 1
        self.stats["retrieve_ms"] += (perf_counter() - t0) * 1000.0
        return CandidateSet(
            task_id=spec.task_id,
            constraint_version=spec.constraint_version,
            candidate_version=1,
            pools=pools,
            extras={} if keys else {"unsupported": "retrieval requires a single destination and travel dates"},
        )

    def expand(self, spec: RequestSpec, candidates: CandidateSet, targets: list[ExpansionTarget]) -> CandidateSet:
        t0 = perf_counter()
        if candidates.task_id != spec.task_id:
            raise ValueError("candidate set belongs to a different task")
        if spec.constraint_version < candidates.constraint_version:
            raise ValueError("stale expansion request: spec constraint_version is older than candidates")

        out = candidates.model_copy(deep=True)
        out.candidate_version += 1
        out.constraint_version = spec.constraint_version
        keys = _pool_keys(spec)
        constraints_changed = spec.constraint_version != candidates.constraint_version
        if constraints_changed:
            out.pools = {key: pool for key, pool in out.pools.items() if key in keys}

        # The harness may carry pools forward after a revision. Recheck their
        # eligibility before reporting coverage under the new constraints.
        locked = _locked_ids(spec)
        target_keys = {target.pool_key for target in targets}
        eligible = {}
        for key in keys:
            if not constraints_changed and key not in target_keys:
                continue
            pool, rows = self._eligible_pool(spec, key)
            prior = out.pools.get(key)
            _set_ids(pool, prior.ids if prior else [], rows, locked)
            out.pools[key] = pool
            eligible[key] = rows

        for target in targets:
            if target.pool_key not in eligible:
                continue
            pool = out.pools[target.pool_key]
            seen = set(pool.ids)
            unseen = [row for row in eligible[target.pool_key] if row["id"] not in seen]
            price_column = PRICE_COLUMNS.get(pool.kind)
            if price_column is not None:
                max_price = target.hint.get("max_price")
                if isinstance(max_price, int | float):
                    unseen = [row for row in unseen if row[price_column] <= max_price]
                if target.hint.get("order", "price") == "price":
                    unseen.sort(key=itemgetter(price_column, "id"))
            if target.hint.get("order") == "rank":
                rows = eligible[target.pool_key]
                unseen_ids = {row["id"] for row in unseen}
                ranked = self._rank_ids(spec, pool.kind, rows, len(rows))
                ordered = [entity_id for entity_id in ranked if entity_id in unseen_ids]
            else:
                ordered = [row["id"] for row in unseen]
            added = ordered[: max(0, target.k)]
            pool.ids.extend(added)
            pool.exhausted = len(pool.ids) == pool.total_matching
            out.expansions.append(ExpansionRecord(target=target, added_ids=added, exhausted=pool.exhausted))
        self.stats["expand_calls"] += 1
        self.stats["expand_ms"] += (perf_counter() - t0) * 1000.0
        return out

    def _cache_key(self, spec: RequestSpec, key: str) -> tuple[Any, ...]:
        trip = spec.trip
        predicates = tuple(
            (c.id, c.type, json.dumps(c.value, sort_keys=True))
            for c in spec.active(hard=True)
            if c.type in ("transportation", "room_type", "house_rule", "exclude_entity")
        )
        return (
            str(self.db.path),
            spec.task_id,
            spec.constraint_version,
            key,
            trip.org,
            trip.dest,
            tuple(trip.dates),
            trip.days,
            predicates,
        )

    def _eligible_pool(self, spec: RequestSpec, key: str) -> tuple[CandidatePool, list[dict[str, Any]]]:
        cache_key = self._cache_key(spec, key)
        if self.enable_cache and cache_key in self._pool_cache:
            self.stats["cache_hits"] += 1
            kind, filters, rows = self._pool_cache[cache_key]
            return CandidatePool(key=key, kind=kind, ids=[], filters=list(filters), total_matching=len(rows)), rows
        self.stats["cache_misses"] += 1
        trip = spec.trip
        if key in ("flight:out", "flight:back"):
            kind: EntityKind = "flight"
            if key == "flight:out":
                origin, dest, date = trip.org, trip.dest, trip.dates[0]
            else:
                origin, dest, date = trip.dest, trip.org, trip.dates[-1]
            bans = [c for c in spec.active("transportation", hard=True) if c.value == "no flight"]
            rows = [] if bans else self.db.flights(origin, dest, date, order="dep_time")
            filters = [f"{origin}->{dest} {date}", *(f"{c.id}:{c.value}" for c in bans)]
        else:
            filters = [f"city={trip.dest}"]
            if key.startswith("restaurant:"):
                kind = "restaurant"
                rows = self.db.restaurants(trip.dest, order="rating")
            elif key.startswith("attraction:"):
                kind = "attraction"
                rows = self.db.attractions(trip.dest)
            else:
                kind = "accommodation"
                nights = trip.days - 1
                room_types = spec.active("room_type", hard=True)
                house_rules = spec.active("house_rule", hard=True)
                rows = [
                    row
                    for row in self.db.accommodations(trip.dest, order="rating")
                    if row["min_nights"] <= nights
                    and all(rules.room_type_ok(c.value, row["room_type"]) for c in room_types)
                    and all(rules.house_rule_ok(c.value, row["house_rules"]) for c in house_rules)
                ]
                filters.append(f"min_nights<={nights}")
                filters.extend(f"{c.id}:{c.type}={c.value}" for c in [*room_types, *house_rules])
        exclusions = spec.active("exclude_entity", hard=True)
        excluded = {str(c.value) for c in exclusions}
        rows = [row for row in rows if row["id"] not in excluded]
        filters.extend(f"{c.id}:exclude_entity={c.value}" for c in exclusions)
        if self.enable_cache:
            self._pool_cache[cache_key] = (kind, list(filters), rows)
        return CandidatePool(key=key, kind=kind, ids=[], filters=filters, total_matching=len(rows)), rows


def _pool_keys(spec: RequestSpec) -> list[str]:
    trip = spec.trip
    if trip.visiting_city_number != 1 or not trip.dates:
        return []
    return ["flight:out", "flight:back", f"restaurant:{trip.dest}", f"attraction:{trip.dest}",
            f"accommodation:{trip.dest}"]


def _locked_ids(spec: RequestSpec) -> set[str]:
    ids = set()
    for constraint in spec.active("lock", hard=True):
        value = constraint.value["value"]
        if isinstance(value, str):
            ids.add(value)
        elif isinstance(value, list):
            ids.update(value)
        elif isinstance(value, dict) and value.get("flight_id"):
            ids.add(value["flight_id"])
    return ids


def _initial_ids(spec: RequestSpec, kind: EntityKind, rows: list[dict[str, Any]], k: int) -> list[str]:
    if kind != "restaurant":
        return [row["id"] for row in rows[:k]]

    # Required cuisines are covered across meals. Reserve slots for coverage
    # within k while keeping all city restaurants eligible for later expansion.
    wanted = list(dict.fromkeys(cuisine for c in spec.active("cuisine", hard=True) for cuisine in c.value))
    selected = []
    covered: set[str] = set()
    for cuisine in wanted:
        if len(selected) >= k:
            break
        if cuisine in covered:
            continue
        match = next((row for row in rows if rules.cuisines_matched([cuisine], row["cuisines"])), None)
        if match is not None:
            selected.append(match["id"])
            covered.update(rules.cuisines_matched(wanted, match["cuisines"]))
    return list(dict.fromkeys([*selected, *(row["id"] for row in rows)]))[:k]


def _set_ids(pool: CandidatePool, ids: list[str], rows: list[dict[str, Any]], locked: set[str]) -> None:
    eligible = {row["id"] for row in rows}
    retained = [entity_id for entity_id in ids if entity_id in eligible]
    anchors = [row["id"] for row in rows if row["id"] in locked]
    pool.ids = list(dict.fromkeys([*retained, *anchors]))
    pool.exhausted = len(pool.ids) == pool.total_matching
