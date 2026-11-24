"""Pattern-based parser: proposes the same ops as the LLM parsers, without a
language model.

It is a reference point (how far do surface patterns get on this closed
domain?), a zero-cost fallback for demos and CI, and a sanity check on the
dialogue set. It is deliberately conservative: a revision it cannot read
becomes a clarification question rather than a guessed constraint.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from contracts.schemas import Plan, RequestSpec
from modules.a_constraints import vocab

MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december"]
NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
           "ten": 10, "a single": 1, "single": 1}
ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4,
            "5th": 5}
NUM = r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten)"

_TOKEN = r"(?:St\.|Ft\.|Mt\.|[A-Z][a-zA-Z'\-]*)"
CITY = rf"({_TOKEN}(?:\s+{_TOKEN})*)"
NOT_CITY = {m.capitalize() for m in MONTHS} | {
    "We", "Our", "I", "My", "Please", "Could", "Can", "The", "This", "It", "They", "Us", "Me", "A", "In", "On",
    "During", "Regarding", "For", "Also", "And", "Additionally", "Importantly", "Overall", "As", "Consider",
}
ORG_CUES = (r"from", r"departing(?: from)?", r"leaving(?: from)?", r"starting(?: from| in| at| off in)?",
            r"beginning(?: in| from)?", r"begins? (?:in|from|at)", r"commenc(?:es|ing) in", r"initiating from", r"originating (?:from|in)",
            r"setting off from", r"embark(?:ing)? (?:on [\w ]+? )?from", r"out of")
DEST_CUES = (r"to", r"heading (?:to|for|over to)", r"headed (?:to|for)", r"going to", r"arriving (?:in|at)",
             r"end(?:ing|s)? in", r"journeying to", r"travel(?:l)?ing to", r"moving to", r"proceed(?:ing)? to",
             r"visiting", r"explore", r"exploring", r"concluding in", r"destined for", r"bound for", r"reach(?:ing)?",
             r"and then to", r"towards?", r"destination(?: is| of)?", r"in")


def _num(s: str) -> int | None:
    s = s.lower().strip()
    return int(s) if s.isdigit() else NUMBERS.get(s)


def _span(text: str, m: re.Match[str]) -> str:
    return text[m.start():m.end()]


def _clauses(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?;])\s+|,\s*(?:but|and|while|although)\s+|\s+but\s+|\s+and also\s+", text)
    return [p.strip() for p in parts if p and p.strip(" .,!?;")]


# --------------------------------------------------------------------------- constraint detectors
NEG = r"(?:\b(?:no|not|never|without|avoid|cannot|can't|won't|don't|do not|prefer not|rather not|nothing)\b|n't\b)"
WITHDRAW_CUES = re.compile(
    r"\b(no longer|not needed|don't need|do not need|doesn't need|don't require|do not require|drop|remove|forget"
    r"|ignore|doesn't matter|does not matter|not important|don't care|do not care|don't mind|do not mind"
    r"|is fine|are fine|is okay|are okay|is ok|are ok|is allowed|are allowed|can fly|can drive|okay with"
    r"|fine with|ok with|lift|scrap|cancel)\b", re.I)


def detect_house_rules(text: str) -> list[tuple[str, str]]:
    pats = {
        "smoking": r"\bsmok(?:e|ing|er|ers)\b",
        "parties": r"\bpart(?:y|ies)\b(?!\s+of\b)",
        "children under 10": r"\b(?:children|kids|child|kid)\b",
        "visitors": r"\b(?:visitors?|visitor-friendly|guests)\b",
        "pets": r"\b(?:pets?|pet-friendly|dogs?|cats?)\b",
    }
    out = []
    for value, p in pats.items():
        m = re.search(p, text, re.I)
        if m:
            out.append((value, _span(text, m)))
    return out


def detect_room_type(text: str) -> tuple[str, str] | None:
    pats = [
        ("not shared room", r"\b(?:not\s+(?:be\s+)?shared|non-?\s?shared|no shared|aren't shared|unshared)\b"),
        ("entire room", r"\b(?:entire|whole)\s+(?:rooms?|homes?|apartments?|apt|places?|units?|houses?)\b"
                        r"|rooms? to ourselves"),
        ("private room", r"\bprivate\s+rooms?\b"),
        ("shared room", r"\bshared\s+rooms?\b"),
    ]
    for value, p in pats:
        m = re.search(p, text, re.I)
        if m:
            return value, _span(text, m)
    return None


def detect_transport(text: str) -> list[tuple[str, str, bool]]:
    """(value, span, negated). negated=True means the user forbids the mode
    (the constraint applies); False means they allow it (withdraw)."""
    out = []
    for value, mode in (("no flight", r"(?:fl(?:y|ying|ights?|own)|airplanes?|planes?|air travel)"),
                        ("no self-driving", r"(?:self-?\s?driv(?:e|ing)|driv(?:e|ing)(?: ourselves| myself)?"
                                            r"|rental car|car rental|road trip)")):
        neg = re.search(rf"{NEG}[^.;]{{0,45}}?\b{mode}", text, re.I) or \
            re.search(rf"\b{mode}\b[^.;]{{0,20}}?\b(?:is|are)\s+(?:out|not an option|off the table)", text, re.I) or \
            re.search(rf"\bnon-?\s?{mode}", text, re.I) or re.search(rf"\b{mode}[- ]free\b", text, re.I)
        if neg:
            out.append((value, _span(text, neg), True))
            continue
        pos = re.search(rf"\b{mode}\b", text, re.I)
        if pos:
            out.append((value, _span(text, pos), False))
    return out


def detect_cuisines(text: str) -> list[tuple[str, str]]:
    out = []
    for c in vocab.CUISINES:
        m = re.search(rf"\b{re.escape(c)}\b", text, re.I if c not in ("Tea", "Cafe") else 0)
        if m:
            out.append((c, _span(text, m)))
    return out


UNSUPPORTED = re.compile(
    r"\b(pool|gym|spa|wi-?fi|parking|beach\s?front|ocean view|sea view|vegetarian|vegan|gluten[- ]free|halal|kosher"
    r"|wheelchair|elevator|breakfast included|near (?:the )?(?:airport|downtown|city center|centre|beach)"
    r"|walking distance|michelin|star hotel|\d-star|balcony|kitchen|quiet|hot tub|sauna|late check-?out"
    r"|opening hours|open late|museum pass|tickets?)\b", re.I)


# --------------------------------------------------------------------------- itinerary references
FIELD_PAT = re.compile(r"\b(hotels?|accommodations?|lodging|airbnb|flights?|breakfasts?|lunch(?:es)?|dinners?"
                       r"|attractions?|sights?|sightseeing)\b", re.I)
DAY_PAT = re.compile(r"\bday\s*(\d+|one|two|three|four|five)\b|\b(first|second|third|fourth|fifth|1st|2nd|3rd|4th"
                     r"|5th|last|final)\s+day\b", re.I)


def _field_of(word: str) -> str:
    w = word.lower()
    if w.startswith(("hotel", "accommodation", "lodging", "airbnb")):
        return "accommodation"
    if w.startswith("flight"):
        return "transportation"
    if w.startswith("breakfast"):
        return "breakfast"
    if w.startswith("lunch"):
        return "lunch"
    if w.startswith("dinner"):
        return "dinner"
    return "attractions"


def _day_of(text: str, n_days: int) -> int | None:
    m = DAY_PAT.search(text)
    if not m:
        return None
    if m.group(1):
        return _num(m.group(1))
    w = m.group(2).lower()
    return n_days if w in ("last", "final") else ORDINALS.get(w)


def _fields_in(text: str) -> list[str]:
    return list(dict.fromkeys(_field_of(m.group(1)) for m in FIELD_PAT.finditer(text)))


# --------------------------------------------------------------------------- parser
class RuleParser:
    # --------------------------------------------------------------- turn 0
    def initial(self, text: str, need_trip: bool = True) -> list[dict[str, Any]]:
        """``need_trip=False`` when the frame is supplied elsewhere (gold frame in controlled runs)."""
        ops: list[dict[str, Any]] = []
        trip, missing = self._trip(text)
        if trip is None and not need_trip:
            pass
        elif trip is None:
            ops.append({"op": "clarify", "question": f"Could you tell me the {' and '.join(missing)} of the trip?"})
        else:
            ops.append(trip)
        m = re.search(r"\$\s?([\d,]+(?:\.\d+)?)", text)
        if m:
            ops.append({"op": "set_budget", "value": m.group(1), "source": _span(text, m)})
        ops += self._constraint_ops(text, initial=True)
        return ops

    def _trip(self, text: str) -> tuple[dict[str, Any] | None, list[str]]:
        org, dest, org_span, dest_span = self._cities(text)
        dates, dates_span = self._dates(text)
        people, people_span = self._people(text)
        missing = [name for name, v in (("departure city", org), ("destination", dest), ("travel dates", dates),
                                        ("number of travellers", people)) if not v]
        if missing:
            return None, missing
        spans = [s for s in (org_span, dest_span, dates_span, people_span) if s]
        return {"op": "set_trip", "org": org, "dest": dest, "days": len(dates), "dates": dates,
                "people_number": people, "source": max(spans, key=len)}, []

    @staticmethod
    def _cities(text: str) -> tuple[str | None, str | None, str | None, str | None]:
        def clean(c: str) -> str | None:
            words = c.split()
            while words and words[-1] in NOT_CITY:
                words.pop()
            while words and words[0] in NOT_CITY:
                words.pop(0)
            return " ".join(words) or None

        m = re.search(rf"\bfrom\s+{CITY}\s+(?:to|and (?:heading|going|traveling|travelling) to)\s+{CITY}", text)
        if m and clean(m.group(1)) and clean(m.group(2)):
            return clean(m.group(1)), clean(m.group(2)), _span(text, m), None
        org = dest = org_span = dest_span = None
        best_org = None
        for cue in ORG_CUES:
            for mm in re.finditer(rf"\b{cue}\s+{CITY}", text):
                c = clean(mm.group(1))
                if c and (best_org is None or mm.start() < best_org[0]):
                    best_org = (mm.start(), c, _span(text, mm))
                    break
        if best_org:
            _, org, org_span = best_org
        best_dest = None
        for rank, cue in enumerate(DEST_CUES):
            for mm in re.finditer(rf"\b{cue}\s+{CITY}", text):
                c = clean(mm.group(1))
                if c and c != org:
                    key = (rank == len(DEST_CUES) - 1, mm.start())  # the bare "in" cue only as a last resort
                    if best_dest is None or key < best_dest[0]:
                        best_dest = (key, c, _span(text, mm))
                    break
        if best_dest:
            _, dest, dest_span = best_dest
        return org, dest, org_span, dest_span

    @staticmethod
    def _dates(text: str) -> tuple[list[str] | None, str | None]:
        months = "|".join(m.capitalize() for m in MONTHS)
        found = list(re.finditer(rf"\b({months})\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", text))
        if not found:
            return None, None
        ym = re.search(r"\b(20\d\d)\b", text)
        year = int(ym.group(1)) if ym else 2022
        month = MONTHS.index(found[0].group(1).lower()) + 1
        try:
            start = date(year, month, int(found[0].group(2)))
        except ValueError:
            return None, None
        days = None
        dm = re.search(rf"\b{NUM}[- ]days?\b|\b(?:for|of|spanning|lasting|over)\s+{NUM}\s+days\b", text, re.I)
        if dm:
            days = _num(dm.group(1) or dm.group(2))
        if days is None:
            end = None
            if len(found) > 1:
                m2 = MONTHS.index(found[1].group(1).lower()) + 1
                end = date(year, m2, int(found[1].group(2)))
            else:
                em = re.search(r"\b(?:to|until|through|-)\s*(\d{1,2})(?:st|nd|rd|th)\b", text[found[0].end():])
                if em:
                    end = date(year, month, int(em.group(1)))
            if end is None or end < start:
                return None, None
            days = (end - start).days + 1
        dates = [(start + timedelta(days=i)).isoformat() for i in range(days)]
        return dates, _span(text, found[0])

    @staticmethod
    def _people(text: str) -> tuple[int | None, str | None]:
        pats = [rf"\b(?:group|party|family|team) of\s+{NUM}\b",
                rf"\b{NUM}\s+(?:people|persons|individuals|travell?ers|adults|friends|of us|guests)\b",
                rf"(?<!age )\b(?:for|of)\s+{NUM}\b(?!\s*(?:-|\s)?(?:days?|nights?|cities|city|%|percent|years?))",
                rf"\baccommodate\s+{NUM}\b"]
        for p in pats:
            m = re.search(p, text, re.I)
            if m and _num(m.group(1)):
                return _num(m.group(1)), _span(text, m)
        for word, n in (("duo", 2), ("couple", 2), ("pair", 2), ("solo", 1), ("myself", 1), ("alone", 1),
                        ("an individual", 1), ("one person", 1), ("a single person", 1)):
            m = re.search(rf"\b{word}\b", text, re.I)
            if m:
                return n, _span(text, m)
        if re.search(r"\b(?:we|our|us|we're|we'll|we'd)\b", text, re.I):
            return None, None
        # TravelPlanner convention: a request that never mentions companions is for one person
        m = re.search(r"\b(?:me|my|I)\b", text) or re.search(r"\S+", text)
        return (1, _span(text, m)) if m else (None, None)

    # ----------------------------------------------------- constraint mentions
    def _constraint_ops(self, text: str, initial: bool) -> list[dict[str, Any]]:
        ops: list[dict[str, Any]] = []
        withdraw = bool(WITHDRAW_CUES.search(text)) and not initial
        rt = detect_room_type(text)
        text_wo_party = re.sub(r"\b(?:group|party) of\s+\w+", "", text, flags=re.I)
        for value, span in detect_house_rules(text_wo_party):
            if value == "children under 10" and initial and not re.search(r"under|10|ten|young", text, re.I):
                continue
            ops.append({"op": "withdraw" if withdraw else "add", "type": "house_rule", "value": value,
                        "source": span})
        if rt:
            ops.append({"op": "withdraw" if withdraw else "add", "type": "room_type", "value": rt[0],
                        "source": rt[1]})
        for value, span, negated in detect_transport(text):
            if negated and not withdraw:
                ops.append({"op": "add", "type": "transportation", "value": value, "source": span})
            elif not initial and (withdraw or not negated):
                if withdraw or re.search(r"\b(fine|okay|ok|allowed|can|may|happy to)\b", text, re.I):
                    ops.append({"op": "withdraw", "type": "transportation", "value": value, "source": span})
        cs = detect_cuisines(text)
        if withdraw and not cs and re.search(r"\b(cuisines?|food)\b", text, re.I):
            ops.append({"op": "withdraw", "type": "cuisine", "source": text})
        if withdraw and not rt and re.search(r"\broom types?\b", text, re.I):
            ops.append({"op": "withdraw", "type": "room_type", "source": text})
        if withdraw and not ops and re.search(r"\bhouse rules?\b", text, re.I):
            ops.append({"op": "withdraw", "type": "house_rule", "source": text})
        if cs:
            src = text if len(cs) > 1 else cs[0][1]
            if withdraw:
                ops.append({"op": "withdraw", "type": "cuisine", "value": [c for c, _ in cs], "source": src})
            else:
                op = {"op": "add", "type": "cuisine", "value": [c for c, _ in cs], "source": src}
                if not initial and re.search(r"\bonly\b|\binstead\b", text, re.I):
                    op["replace"] = True
                ops.append(op)
        return ops

    # --------------------------------------------------------------- revisions
    def revision(self, text: str, prev: RequestSpec, plan: Plan | None) -> list[dict[str, Any]]:
        n_days = len(plan.days) if plan else prev.trip.days
        ops: list[dict[str, Any]] = []
        keep_rest = False
        for clause in _clauses(text):
            got = self._clause(clause, prev, plan, n_days)
            if got == "noop":
                keep_rest = True
                continue
            ops += got
        if not ops:
            if keep_rest or re.search(r"\b(looks good|sounds good|perfect|great|thanks|thank you|ok|okay|fine)\b",
                                      text, re.I):
                return [{"op": "noop"}]
            return [{"op": "clarify", "question": "I am not sure what you would like to change. Could you rephrase "
                                                  "the change (budget, items to keep or replace, or requirements)?"}]
        return ops

    def _clause(self, c: str, prev: RequestSpec, plan: Plan | None, n_days: int) -> list[dict[str, Any]] | str:
        low = c.lower()
        ops: list[dict[str, Any]] = []
        if re.search(r"\b(everything|all) else\b|\bthe rest\b|\bother (requirements|constraints|things)\b"
                     r"|\bunchanged\b|\bstays? the same\b|\bas (it|they) (is|are)\b", low) and \
                not re.search(r"\$|\d+\s*%|percent", low) and not FIELD_PAT.search(re.sub(
                    r"\b(everything|all) else\b.*", "", low)):
            return "noop"

        # budget
        b = self._budget(c)
        if b is not None:
            ops.append(b)

        fields = _fields_in(c)
        day = _day_of(c, n_days)
        unlock = re.search(r"\b(unlock|no longer (?:need to |have to )?keep|don't (?:need|have) to keep|"
                           r"do not (?:need|have) to keep|(?:remove|release|drop|lift|cancel|undo|clear)\b[^.]{0,25}"
                           r"\b(?:lock|locks|hold)|(?:can|may) (?:now )?(?:be )?change(?:d)?|free to change|"
                           r"(?:fine|okay|ok) to change|doesn't have to stay|does not have to stay)", low)
        lock = re.search(r"\b(keep|lock|retain|preserve|hold on to|stick with|don't change|do not change|"
                         r"leave\b[^.]{0,30}\b(?:as is|unchanged|alone)|maintain)\b", low)
        exclude = re.search(r"\b(replace|swap|change|switch|don't like|do not like|dislike|hate|not a fan of|"
                            r"avoid|get rid of|different|another|instead of|too expensive|remove)\b", low)
        unsup = UNSUPPORTED.search(c)

        if unlock and (fields or re.search(r"\blocks?\b", low)):
            if fields:
                for f in fields:
                    ops.append(self._slot_op("unlock", f, day, c))
            else:
                ops.append({"op": "unlock", "all": True, "source": c})
            fields = []
        elif lock and fields and (not exclude or re.search(r"\b(don't|do not|never) change\b|\bleave\b", low)):
            for f in fields:
                ops.append(self._slot_op("lock", f, day, c))
            fields = []
        elif lock and not fields and not ops and re.search(r"\b(it|this|that|them|these)\b", low) and \
                not re.search(r"budget|cost|price", low):
            return [{"op": "clarify", "question": "Which part of the itinerary would you like me to keep?"}]
        elif exclude and fields and not unsup:
            for f in fields:
                if f in ("breakfast", "lunch", "dinner", "attractions") and day is None:
                    days_with = [d.day for d in plan.days if getattr(d, f)] if plan else []
                    if len(days_with) == 1:
                        ops.append(self._slot_op("exclude", f, days_with[0], c))
                    else:
                        ops.append({"op": "clarify", "question": f"Which day's {f} would you like me to replace?"})
                else:
                    if f == "transportation" and day is None:
                        if re.search(r"\b(return|back|home)\b", low):
                            day = n_days
                        elif re.search(r"\b(outbound|first|departing|there)\b", low):
                            day = 1
                    ops.append(self._slot_op("exclude", f, day, c))
            fields = []

        if unsup:
            ops.append({"op": "unsupported", "text": c.strip(" .,!?"), "source": c})
            return ops
        ops += self._constraint_ops(c, initial=False)
        return ops

    @staticmethod
    def _slot_op(kind: str, f: str, day: int | None, src: str) -> dict[str, Any]:
        op: dict[str, Any] = {"op": kind, "field": f, "source": src}
        if day is not None:
            op["day"] = day
        return op

    @staticmethod
    def _budget(c: str) -> dict[str, Any] | None:
        low = c.lower()
        down = re.search(r"\b(cut|reduce|lower|decrease|drop|trim|slash|less|cheaper|down|off|save|shave|tighten)\b",
                         low)
        up = re.search(r"\b(increase|raise|more|up|extra|higher|boost|add|bump|expand)\b", low)
        money_word = re.search(r"\b(budget|cost|costs|spend|spending|price|expensive|cheaper|money|total)\b", low)
        pm = re.search(r"(\d+(?:\.\d+)?)\s*(%|percent)", low)
        if pm and (money_word or down or up):
            p = float(pm.group(1)) / 100
            if down or not up:
                return {"op": "scale_budget", "factor": round(1 - p, 6), "source": c}
            return {"op": "scale_budget", "factor": round(1 + p, 6), "source": c}
        dm = re.search(r"\$\s?([\d,]+(?:\.\d+)?)", c)
        if dm and (money_word or down or up):
            amount = int(float(dm.group(1).replace(",", "")))
            if re.search(r"\bby\s+\$", low) or re.search(r"\$\s?[\d,]+(?:\.\d+)?\s+(less|more|lower|cheaper|higher)",
                                                          low) or (re.search(r"\b(another|extra|additional)\b", low)):
                sign = -1 if (down and not up) or re.search(r"\$\s?[\d,]+\s+(less|lower|cheaper)", low) else 1
                return {"op": "adjust_budget", "delta": sign * amount, "source": c}
            return {"op": "set_budget", "value": amount, "source": c}
        if re.search(r"\b(cheaper|less expensive|more affordable|lower (?:the )?(?:cost|price|budget)|save (?:some )?"
                     r"money|cut (?:the )?costs?|reduce (?:the )?(?:cost|budget|spending)|tighter budget|"
                     r"spend less|bit less|lower budget)\b", low):
            return {"op": "clarify", "question": "By how much should I reduce the budget? Please give an amount or a "
                                                 "percentage."}
        if re.search(r"\b(more budget|increase (?:the )?budget|raise (?:the )?budget|spend more|bigger budget)\b", low):
            return {"op": "clarify", "question": "What should the new total budget be?"}
        return None
