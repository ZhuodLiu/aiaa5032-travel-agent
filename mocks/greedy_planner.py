"""Module C stand-in: greedy planner for single-destination trips (all 60
three-day validation tasks).

* Fresh solve (no previous plan, or scope level 0): cheapest valid option per
  category (round-trip transport, one hotel, meals with cuisine cover,
  one attraction per full day), then spend the remaining budget on
  higher-rated hotel/restaurants (hard constraints first, then preferences,
  as in proposal §4.4). Locked slots are kept.
* Repair (previous plan, scope level 1-3): start from the previous plan, fix
  self-detected violations, then while over budget apply the replacement with
  the largest saving inside the editable scope. Level 1 = violating slots
  (+ meals when cuisine/budget is the problem), 2 = + hotel and attractions,
  3 = every unlocked slot.

Lets D develop the loop on real tasks; C's Z3 planner replaces it. Not a
reported baseline.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from common import rules
from common.db import TravelDB
from contracts.registry import register
from contracts.schemas import (
    CandidateSet,
    Capabilities,
    Conflict,
    DayPlan,
    Plan,
    RepairScope,
    RequestSpec,
    SolveResult,
    Transport,
)

MEALS = ("breakfast", "lunch", "dinner")


class Infeasible(Exception):
    def __init__(self, message: str, pool_keys: list[str] | None = None, slots: list[str] | None = None,
                 constraint_ids: list[str] | None = None):
        super().__init__(message)
        self.conflict = Conflict(message=message, pool_keys=pool_keys or [], slots=sorted(slots or []),
                                 constraint_ids=constraint_ids or [])


@register("planner", "greedy")
class GreedyPlanner:
    capabilities = Capabilities(name="greedy", supports_locks=True, supports_min_change=True,
                                supports_repair_scope=True)

    def __init__(self, db: TravelDB, **_: Any):
        self.db = db

    def solve(self, spec: RequestSpec, candidates: CandidateSet, prev_plan: Plan | None, scope: RepairScope,
              time_limit_s: float) -> SolveResult:
        t0 = time.time()
        trip = spec.trip

        def ms() -> int:
            return int((time.time() - t0) * 1000)

        if trip.visiting_city_number != 1 or trip.days < 3:
            return SolveResult(task_id=spec.task_id, status="error", scope=scope,
                               message="greedy mock supports single-destination trips of at least 3 days")
        w = _World(self.db, spec, candidates)
        try:
            if prev_plan is None or scope.level == 0:
                plan = w.fresh(plan_version=prev_plan.plan_version + 1 if prev_plan else 1)
                editable = None
            else:
                plan, editable = w.repair(prev_plan, scope)
        except Infeasible as e:
            return SolveResult(task_id=spec.task_id, status="infeasible", scope=scope, conflict=e.conflict,
                               message=str(e), solver_time_ms=ms())
        return SolveResult(
            task_id=spec.task_id,
            status="feasible",
            plan=plan,
            total_cost=w.cost(w.slots_of(plan)),
            changed_slots=plan.changed_slots(prev_plan),
            preference_score=w.preference(w.slots_of(plan)),
            optimal=False,
            scope=RepairScope(level=scope.level, editable_slots=editable, frozen_slots=scope.frozen_slots),
            solver_time_ms=ms(),
        )


class _World:
    def __init__(self, db: TravelDB, spec: RequestSpec, cand: CandidateSet):
        t = spec.trip
        self.db, self.spec = db, spec
        self.n, self.org, self.dest, self.people, self.nights = t.days, t.org, t.dest, t.people_number, t.days - 1
        self.budget = spec.budget()
        self.locks = spec.locks()
        self.excluded = spec.excluded()
        self.cuisines = [c for con in spec.active("cuisine") for c in con.value]
        self.cuisine_ids = [c.id for c in spec.active("cuisine")]
        self.forbidden = {rules.TRANSPORT_FORBIDDEN[c.value] for c in spec.active("transportation")}
        self.room_types = [c.value for c in spec.active("room_type")]
        self.house_rules = [c.value for c in spec.active("house_rule")]
        self.cand = cand
        self._rows: dict[str, dict | None] = {}

        self.out_slot, self.back_slot = "day1.transportation", f"day{self.n}.transportation"
        self.acc_slots = [f"day{d}.accommodation" for d in range(1, self.n)]
        self.req_meals = [f"day{d}.{m}" for d in range(2, self.n) for m in MEALS]
        self.opt_meals = ["day1.dinner", f"day{self.n}.breakfast", f"day{self.n}.lunch"]
        self.attr_slots = [f"day{d}.attractions" for d in range(2, self.n)]
        self.k_rest, self.k_attr, self.k_acc = (f"restaurant:{self.dest}", f"attraction:{self.dest}",
                                                f"accommodation:{self.dest}")

    # ------------------------------------------------------------ helpers
    def row(self, i: str) -> dict | None:
        if i not in self._rows:
            self._rows[i] = self.db.get(i)
        return self._rows[i]

    def pool(self, key: str) -> list[str]:
        p = self.cand.pools.get(key)
        return [i for i in (p.ids if p else []) if i not in self.excluded]

    def open_pools(self, keys: list[str]) -> list[str]:
        return [k for k in keys if k in self.cand.pools and not self.cand.pools[k].exhausted]

    def meal_cost(self, rid: str | None) -> int:
        return TravelDB.meal_cost(self.row(rid), self.people) if rid else 0

    def night_cost(self, aid: str | None) -> int:
        return TravelDB.stay_cost(self.row(aid), self.people) if aid else 0

    def transport_cost(self, t: Transport | None) -> int:
        if t is None or t.mode == "unknown":  # unknown legs are always repaired (see `bad`)
            return 0
        if t.mode == "flight":
            return TravelDB.flight_cost(self.row(t.flight_id), self.people)
        leg = self.db.ground(t.origin, t.dest)
        cost = TravelDB.ground_cost(leg, t.mode, self.people) if leg else None
        if cost is None:
            raise Infeasible(f"no ground route {t.origin}->{t.dest}")
        return cost

    def covers(self, rid: str | None) -> set[str]:
        return rules.cuisines_matched(self.cuisines, self.row(rid)["cuisines"]) if rid else set()

    def covered(self, S: dict[str, Any]) -> set[str]:
        out: set[str] = set()
        for s in self.req_meals + self.opt_meals:
            out |= self.covers(S.get(s))
        return out

    def rest_ok(self, rid: str) -> bool:
        r = self.row(rid)
        return r is not None and rid not in self.excluded and r["city"] == self.dest

    def acc_ok(self, aid: str) -> bool:
        r = self.row(aid)
        return (r is not None and aid not in self.excluded and r["city"] == self.dest
                and r["min_nights"] <= self.nights
                and all(rules.room_type_ok(v, r["room_type"]) for v in self.room_types)
                and all(rules.house_rule_ok(v, r["house_rules"]) for v in self.house_rules))

    def best_acc(self) -> str | None:
        ok = [a for a in self.pool(self.k_acc) if self.acc_ok(a)]
        return min(ok, key=lambda a: (self.night_cost(a), a)) if ok else None

    def leg_options(self, origin: str, dest: str, pool_key: str) -> list[Transport]:
        opts: list[Transport] = []
        if "flight" not in self.forbidden:
            opts += [Transport(mode="flight", origin=origin, dest=dest, flight_id=f)
                     for f in self.pool(pool_key) if self.row(f)]
        leg = self.db.ground(origin, dest)
        if leg is not None and leg.feasible:
            opts += [Transport(mode=m, origin=origin, dest=dest) for m in ("self-driving", "taxi")
                     if m not in self.forbidden]
        return opts

    def best_pair(self, fixed_out: Transport | None, fixed_back: Transport | None) -> tuple[Transport, Transport] | None:
        outs = [fixed_out] if fixed_out else self.leg_options(self.org, self.dest, "flight:out")
        backs = [fixed_back] if fixed_back else self.leg_options(self.dest, self.org, "flight:back")
        pairs = [(a, b) for a in outs for b in backs if not rules.modes_conflict({a.mode, b.mode})]
        if not pairs:
            return None
        return min(pairs, key=lambda p: self.transport_cost(p[0]) + self.transport_cost(p[1]))

    def cost(self, S: dict[str, Any]) -> int:
        total = self.transport_cost(S.get(self.out_slot)) + self.transport_cost(S.get(self.back_slot))
        total += sum(self.meal_cost(S.get(s)) for s in self.req_meals + self.opt_meals)
        total += sum(self.night_cost(S.get(s)) for s in self.acc_slots)
        return total

    def slots_of(self, plan: Plan) -> dict[str, Any]:
        S: dict[str, Any] = {}
        for d in plan.days:
            S[f"day{d.day}.transportation"] = d.transportation
            for m in MEALS:
                S[f"day{d.day}.{m}"] = getattr(d, m)
            S[f"day{d.day}.attractions"] = list(d.attractions)
            S[f"day{d.day}.accommodation"] = d.accommodation
        return S

    def build(self, S: dict[str, Any], version: int) -> Plan:
        days = []
        for d in range(1, self.n + 1):
            cc = f"from {self.org} to {self.dest}" if d == 1 else f"from {self.dest} to {self.org}" if d == self.n else self.dest
            t = S.get(f"day{d}.transportation")
            days.append(DayPlan(
                day=d, current_city=cc,
                transportation=Transport(**t) if isinstance(t, dict) else t,
                breakfast=S.get(f"day{d}.breakfast"), lunch=S.get(f"day{d}.lunch"), dinner=S.get(f"day{d}.dinner"),
                attractions=list(S.get(f"day{d}.attractions") or []), accommodation=S.get(f"day{d}.accommodation"),
            ))
        return Plan(task_id=self.spec.task_id, plan_version=version, days=days)

    def _locked(self, slot: str) -> Any:
        v = self.locks.get(slot)
        return Transport(**v) if isinstance(v, dict) else v

    # -------------------------------------------------------------- fresh
    def fresh(self, plan_version: int) -> Plan:
        S: dict[str, Any] = {}
        pair = self.best_pair(self._locked(self.out_slot), self._locked(self.back_slot))
        if pair is None:
            raise Infeasible("no allowed transportation for the round trip", ["flight:out", "flight:back"],
                             [self.out_slot, self.back_slot])
        S[self.out_slot], S[self.back_slot] = pair

        locked_acc = [self.locks[s] for s in self.acc_slots if s in self.locks]
        aid = locked_acc[0] if locked_acc else self.best_acc()
        if aid is None:
            raise Infeasible("no candidate accommodation satisfies the constraints", [self.k_acc], self.acc_slots)
        for s in self.acc_slots:
            S[s] = self.locks.get(s, aid)

        S.update(self.choose_meals({s: self.locks[s] for s in self.req_meals + self.opt_meals if s in self.locks}))
        used = {a for s in self.attr_slots if s in self.locks for a in self.locks[s]}
        for s in self.attr_slots:
            S[s] = self.locks.get(s) or self.next_attractions(used, s)
        self.check_budget(S, editable=None)
        self.upgrade(S)
        return self.build(S, plan_version)

    def rating(self, entity_id: str | None) -> float:
        r = self.row(entity_id) if entity_id else None
        return float(r["rating"]) if r else 0.0

    def preference(self, S: dict[str, Any]) -> float:
        rated = [S.get(s) for s in self.req_meals + self.opt_meals + self.acc_slots[:1] if S.get(s)]
        return round(sum(self.rating(x) for x in rated) / len(rated), 3) if rated else 0.0

    def upgrade(self, S: dict[str, Any]) -> None:
        """One greedy pass: best-rated hotel that fits the slack, then the
        best-rated unused restaurant per meal slot, keeping cuisine cover."""
        limit = self.budget if self.budget is not None else float("inf")
        if not any(s in self.locks for s in self.acc_slots):
            cur = S[self.acc_slots[0]]
            slack = limit - self.cost(S)
            fits = [a for a in self.pool(self.k_acc) if self.acc_ok(a)
                    and (self.night_cost(a) - self.night_cost(cur)) * len(self.acc_slots) <= slack]
            best = max(fits, key=lambda a: (self.rating(a), -self.night_cost(a), a), default=cur)
            if self.rating(best) > self.rating(cur):
                for s in self.acc_slots:
                    S[s] = best
        wanted = set(self.cuisines)
        for s in self.req_meals + self.opt_meals:
            cur = S.get(s)
            if cur is None or s in self.locks:
                continue
            slack = limit - self.cost(S)
            used = {S.get(x) for x in self.req_meals + self.opt_meals}
            fits = [r for r in self.pool(self.k_rest) if self.rest_ok(r) and r not in used
                    and self.meal_cost(r) - self.meal_cost(cur) <= slack
                    and wanted & self.covered(S) <= self.covered({**S, s: r})]
            best = max(fits, key=lambda r: (self.rating(r), -self.meal_cost(r), r), default=cur)
            if self.rating(best) > self.rating(cur):
                S[s] = best

    def choose_meals(self, fixed: dict[str, str]) -> dict[str, str]:
        used = set(fixed.values())
        covered = set().union(*(self.covers(r) for r in used)) if used else set()
        cands = sorted((r for r in self.pool(self.k_rest) if self.rest_ok(r) and r not in used),
                       key=lambda r: (self.meal_cost(r), r))
        picks: list[str] = []
        for c in self.cuisines:
            if c in covered:
                continue
            opts = [r for r in cands if r not in picks and c in self.covers(r)]
            if not opts:
                raise Infeasible(f"no candidate restaurant serves {c}", [self.k_rest], constraint_ids=self.cuisine_ids)
            best = min(opts, key=lambda r: (self.meal_cost(r), -len(self.covers(r) - covered), r))
            picks.append(best)
            covered |= self.covers(best)
        free_req = [s for s in self.req_meals if s not in fixed]
        free_opt = [s for s in self.opt_meals if s not in fixed]
        chosen = picks + [r for r in cands if r not in picks][: max(0, len(free_req) - len(picks))]
        if len(chosen) < len(free_req):
            raise Infeasible("not enough distinct candidate restaurants", [self.k_rest], free_req)
        if len(chosen) > len(free_req) + len(free_opt):
            raise Infeasible("required cuisines do not fit into the available meal slots", [self.k_rest],
                             constraint_ids=self.cuisine_ids)
        out = dict(fixed)
        out.update(zip(free_req + free_opt, chosen, strict=False))
        return out

    def next_attractions(self, used: set[str], slot: str) -> list[str]:
        for a in self.pool(self.k_attr):
            r = self.row(a)
            if r and r["city"] == self.dest and a not in used:
                used.add(a)
                return [a]
        raise Infeasible("not enough candidate attractions", [self.k_attr], [slot])

    def check_budget(self, S: dict[str, Any], editable: set[str] | None) -> None:
        if self.budget is None:
            return
        cost = self.cost(S)
        if cost <= self.budget:
            return
        spend = {
            self.k_rest: sum(self.meal_cost(S.get(s)) for s in self.req_meals + self.opt_meals),
            self.k_acc: sum(self.night_cost(S.get(s)) for s in self.acc_slots),
            "flight:out": self.transport_cost(S.get(self.out_slot)),
            "flight:back": self.transport_cost(S.get(self.back_slot)),
        }
        keys = self.open_pools(sorted(spend, key=lambda k: -spend[k]))
        slots = sorted(editable) if editable is not None else []
        raise Infeasible(f"cheapest plan within the candidates and scope costs {cost} > budget {self.budget}",
                         keys, slots, [c.id for c in self.spec.active("budget")])

    # ------------------------------------------------------------- repair
    def repair(self, prev: Plan, scope: RepairScope) -> tuple[Plan, list[str]]:
        S = self.slots_of(prev)
        all_slots = set(S)
        meals = self.req_meals + self.opt_meals

        bad: set[str] = set()
        for s, v in S.items():
            ids = [v] if isinstance(v, str) else v if isinstance(v, list) else [v.flight_id] if isinstance(v, Transport) and v.flight_id else []
            if any(i in self.excluded for i in ids):
                bad.add(s)
        bad |= {s for s in self.acc_slots if S.get(s) and not self.acc_ok(S[s])}
        bad |= {s for s in (self.out_slot, self.back_slot)
                if S.get(s) and (S[s].mode in self.forbidden or S[s].mode == "unknown")}
        if rules.modes_conflict({S[s].mode for s in (self.out_slot, self.back_slot) if S.get(s)}):
            bad |= {self.out_slot, self.back_slot}
        missing = set(self.cuisines) - self.covered(S)
        over = self.budget is not None and self.cost(S) > self.budget

        if scope.level >= 3:
            E = set(all_slots)
        else:
            E = set(bad)
            if missing or over:
                E |= set(meals)
            if scope.level >= 2:
                E |= set(self.acc_slots) | set(self.attr_slots)
        E |= set(scope.editable_slots or [])
        E -= set(self.locks) | set(scope.frozen_slots)

        frozen_bad = bad - E
        if frozen_bad:
            raise Infeasible("constraint violations in slots outside the editable scope (locked or frozen)",
                             slots=sorted(frozen_bad))

        # 1. clear violating slots, then refill
        for s in bad:
            S[s] = [a for a in S[s] if a not in self.excluded] if s.endswith(".attractions") else None
        if bad & set(self.acc_slots):
            if not set(self.acc_slots) <= E:
                raise Infeasible("the hotel must change but some nights are frozen", slots=self.acc_slots)
            aid = self.best_acc()
            if aid is None:
                raise Infeasible("no candidate accommodation satisfies the constraints", [self.k_acc], self.acc_slots)
            for s in self.acc_slots:
                S[s] = aid
        if S.get(self.out_slot) is None or S.get(self.back_slot) is None:
            pair = self.best_pair(S.get(self.out_slot), S.get(self.back_slot))
            if pair is None:
                raise Infeasible("no allowed transportation", self.open_pools(["flight:out", "flight:back"]),
                                 [self.out_slot, self.back_slot])
            S[self.out_slot], S[self.back_slot] = pair
        for s in self.req_meals:
            if S.get(s) is None:
                S[s] = self._cheapest_unused_restaurant(S, s)
        self._fix_cuisine(S, E)
        used = {a for s in self.attr_slots for a in (S.get(s) or [])}
        for s in self.attr_slots:
            if not S.get(s):
                S[s] = self.next_attractions(used, s)

        # 2. budget: largest saving first, one slot (or the whole hotel stay) at a time
        while self.budget is not None and self.cost(S) > self.budget:
            move = self._best_saving_move(S, E)
            if move is None:
                self.check_budget(S, E)
            else:
                move()
        return self.build(S, prev.plan_version + 1), sorted(E)

    def _cheapest_unused_restaurant(self, S: dict[str, Any], slot: str, need: str | None = None) -> str:
        used = {S.get(s) for s in self.req_meals + self.opt_meals}
        opts = [r for r in self.pool(self.k_rest) if self.rest_ok(r) and r not in used
                and (need is None or need in self.covers(r))]
        if not opts:
            raise Infeasible(f"no unused candidate restaurant{' serving ' + need if need else ''}", [self.k_rest],
                             [slot], self.cuisine_ids if need else None)
        return min(opts, key=lambda r: (self.meal_cost(r), r))

    def _fix_cuisine(self, S: dict[str, Any], E: set[str]) -> None:
        for c in self.cuisines:
            if c in self.covered(S):
                continue
            meals = self.req_meals + self.opt_meals
            free = [s for s in meals if s in E and S.get(s) is None]
            replaceable = [s for s in meals if s in E and S.get(s) and
                           set(self.cuisines) & self.covered(S) <= self.covered({**S, s: None})]
            if replaceable:
                slot = max(replaceable, key=lambda s: self.meal_cost(S[s]))
            elif free:
                slot = free[0]
            else:
                raise Infeasible(f"cannot add a {c} restaurant within the editable scope", slots=meals,
                                 constraint_ids=self.cuisine_ids)
            S[slot] = None
            S[slot] = self._cheapest_unused_restaurant(S, slot, need=c)

    def _best_saving_move(self, S: dict[str, Any], E: set[str]) -> Callable[[], None] | None:
        best: tuple[int, Callable[[], None]] | None = None

        def offer(saving: int, fn: Callable[[], None]) -> None:
            nonlocal best
            if saving > 0 and (best is None or saving > best[0]):
                best = (saving, fn)

        wanted = set(self.cuisines) & self.covered(S)
        for s in self.req_meals + self.opt_meals:
            cur = S.get(s)
            if s not in E or cur is None:
                continue
            if s in self.opt_meals and wanted <= self.covered({**S, s: None}):
                offer(self.meal_cost(cur), lambda s=s: S.__setitem__(s, None))
            try:
                alt = self._cheapest_unused_restaurant({**S, s: None}, s)
            except Infeasible:
                continue
            if wanted <= self.covered({**S, s: alt}):
                offer(self.meal_cost(cur) - self.meal_cost(alt), lambda s=s, alt=alt: S.__setitem__(s, alt))

        if set(self.acc_slots) <= E:
            alt = self.best_acc()
            if alt is not None:
                saving = sum(self.night_cost(S.get(s)) for s in self.acc_slots) - self.night_cost(alt) * len(self.acc_slots)

                def move_acc(alt: str = alt) -> None:
                    for s in self.acc_slots:
                        S[s] = alt

                offer(saving, move_acc)

        out_e, back_e = self.out_slot in E, self.back_slot in E
        if out_e or back_e:
            pair = self.best_pair(None if out_e else S[self.out_slot], None if back_e else S[self.back_slot])
            if pair is not None:
                cur = self.transport_cost(S[self.out_slot]) + self.transport_cost(S[self.back_slot])
                new = self.transport_cost(pair[0]) + self.transport_cost(pair[1])

                def move_tr(pair: tuple[Transport, Transport] = pair) -> None:
                    S[self.out_slot], S[self.back_slot] = pair

                offer(cur - new, move_tr)
        return best[1] if best else None
