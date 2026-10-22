"""Module B stand-in: hard filters + top-k per pool, ranked by rating
(not price, so budget pressure has to be solved by expansion). ``expand``
fetches the next k rows of a pool in the hinted order (default: cheapest).
Stateless: pool queries are re-derived from the spec on every call.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from common import rules
from common.db import KIND_TABLE, TravelDB
from contracts.registry import register
from contracts.schemas import (
    CandidatePool,
    CandidateSet,
    Capabilities,
    ExpansionRecord,
    ExpansionTarget,
    RequestSpec,
)

RANK = {
    "flight": "dep_time, id",
    "restaurant": "rating DESC, id",
    "attraction": "id",
    "accommodation": "rating DESC, id",
}
PRICE = {"flight": "price, id", "restaurant": "avg_cost, id", "attraction": "id", "accommodation": "price, id"}
PRICE_COL = {"flight": "price", "restaurant": "avg_cost", "accommodation": "price"}

Clause = tuple[str, list[Any]]  # (sql, params)


@dataclass
class PoolQuery:
    key: str
    kind: str
    where: list[Clause]
    filters: list[str]
    disabled: str | None = None  # reason this pool is empty by constraint
    seeds: list[Clause] = field(default_factory=list)  # each adds its top 3 rows (e.g. per required cuisine)


@register("retriever", "fixed_topk")
class TopKRetriever:
    capabilities = Capabilities(name="fixed_topk", supports_expansion=True)

    def __init__(self, db: TravelDB, k: int = 20, **_: Any):
        self.db = db
        self.k = k

    # ------------------------------------------------------------------
    def retrieve(self, spec: RequestSpec, k: int | None = None) -> CandidateSet:
        k = k or self.k
        excluded = spec.excluded()
        pools: dict[str, CandidatePool] = {}
        for q in self._queries(spec):
            if q.disabled:
                pools[q.key] = CandidatePool(
                    key=q.key, kind=q.kind, ids=[], filters=[q.disabled], total_matching=0, exhausted=True
                )
                continue
            ids = self._fetch(q, RANK[q.kind], k, excluded)
            for seed in q.seeds:
                ids += self._fetch(q, RANK[q.kind], 3, excluded | set(ids), extra=seed)
            total = self._count(q, excluded)
            pools[q.key] = CandidatePool(
                key=q.key, kind=q.kind, ids=ids, filters=q.filters, total_matching=total, exhausted=len(ids) >= total
            )
        extras = {} if pools else {"unsupported": "multi-city trips are not supported by the mock retriever"}
        return CandidateSet(
            task_id=spec.task_id,
            constraint_version=spec.constraint_version,
            candidate_version=1,
            pools=pools,
            extras=extras,
        )

    def expand(self, spec: RequestSpec, candidates: CandidateSet, targets: list[ExpansionTarget]) -> CandidateSet:
        out = candidates.model_copy(deep=True)
        out.candidate_version += 1
        queries = {q.key: q for q in self._queries(spec)}
        excluded = spec.excluded()
        for t in targets:
            pool, q = out.pools.get(t.pool_key), queries.get(t.pool_key)
            if pool is None or q is None or q.disabled:
                continue
            order = PRICE[q.kind] if t.hint.get("order", "price") == "price" else RANK[q.kind]
            extra: Clause | None = None
            if "max_price" in t.hint and q.kind in PRICE_COL:
                extra = (f"{PRICE_COL[q.kind]} <= ?", [int(t.hint["max_price"])])
            new = self._fetch(q, order, t.k, set(pool.ids) | excluded, extra=extra)
            pool.ids.extend(new)
            pool.total_matching = self._count(q, excluded)
            pool.exhausted = len(pool.ids) >= pool.total_matching or (extra is None and len(new) < t.k)
            out.expansions.append(ExpansionRecord(target=t, added_ids=new, exhausted=pool.exhausted))
        return out

    # ------------------------------------------------------------------
    def _queries(self, spec: RequestSpec) -> list[PoolQuery]:
        trip = spec.trip
        if trip.visiting_city_number != 1:
            return []
        org, dest, nights = trip.org, trip.dest, trip.days - 1
        no_flight = any(c.value == "no flight" for c in spec.active("transportation"))
        route = [("origin = ?", [org]), ("dest = ?", [dest]), ("date = ?", [trip.dates[0]])]
        back = [("origin = ?", [dest]), ("dest = ?", [org]), ("date = ?", [trip.dates[-1]])]
        cuisines = [c for con in spec.active("cuisine") for c in con.value]
        acc = PoolQuery(
            f"accommodation:{dest}",
            "accommodation",
            [("city = ?", [dest]), ("min_nights <= ?", [nights])],
            [f"city={dest}", f"min_nights<={nights}"],
        )
        for c in spec.active("room_type"):
            acc.where.append((rules.ROOM_TYPE_SQL[c.value], []))
            acc.filters.append(f"room_type:{c.value}")
        for c in spec.active("house_rule"):
            acc.where.append(("house_rules NOT LIKE ?", [f"%{rules.HOUSE_RULE_FORBIDDEN[c.value]}%"]))
            acc.filters.append(f"house_rule:{c.value}")
        return [
            PoolQuery("flight:out", "flight", route, [f"{org}->{dest} {trip.dates[0]}"], "no flight" if no_flight else None),
            PoolQuery("flight:back", "flight", back, [f"{dest}->{org} {trip.dates[-1]}"], "no flight" if no_flight else None),
            PoolQuery(
                f"restaurant:{dest}",
                "restaurant",
                [("city = ?", [dest])],
                [f"city={dest}"],
                seeds=[("cuisines LIKE ?", [f"%{c}%"]) for c in cuisines],
            ),
            PoolQuery(f"attraction:{dest}", "attraction", [("city = ?", [dest])], [f"city={dest}"]),
            acc,
        ]

    def _fetch(self, q: PoolQuery, order: str, k: int, skip: set[str], extra: Clause | None = None) -> list[str]:
        where = q.where + ([extra] if extra else [])
        sql = f"SELECT id FROM {KIND_TABLE[q.kind]} WHERE {' AND '.join(w for w, _ in where)} ORDER BY {order} LIMIT ?"
        params = [p for _, ps in where for p in ps] + [k + len(skip)]
        rows = self.db.conn.execute(sql, params).fetchall()
        return [r["id"] for r in rows if r["id"] not in skip][:k]

    def _count(self, q: PoolQuery, excluded: set[str]) -> int:
        clauses, params = [w for w, _ in q.where], [p for _, ps in q.where for p in ps]
        sql = f"SELECT COUNT(*) FROM {KIND_TABLE[q.kind]} WHERE {' AND '.join(clauses)}"
        total = int(self.db.conn.execute(sql, params).fetchone()[0])
        if excluded:
            marks = ",".join("?" * len(excluded))
            hit = self.db.conn.execute(f"{sql} AND id IN ({marks})", [*params, *excluded]).fetchone()[0]
            total -= int(hit)
        return total
