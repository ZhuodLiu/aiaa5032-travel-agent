"""Prompts of the LLM constraint managers. Freeze before held-out testing
(proposal A §4.2); ``PROMPT_VERSION`` is recorded in every update's extras."""

from __future__ import annotations

PROMPT_VERSION = "a-2026-11-30"

_VOCAB = """Supported constraint values (use exactly these spellings):
- house_rule: "smoking" | "parties" | "children under 10" | "visitors" | "pets"   (the accommodation must ALLOW it)
- room_type: "entire room" | "private room" | "shared room" | "not shared room"
- transportation: "no flight" | "no self-driving"
- cuisine: list of cuisines from Chinese, American, Italian, Mexican, Indian, Mediterranean, French,
  Pizza, Cafe, Bakery, Fast Food, Desserts, Seafood, BBQ, Tea
- preference (soft, only when the user explicitly says it is optional): {"field": "<what>", "goal": "min"|"max"}
Itinerary slots are "day<n>.<field>" with field in transportation, breakfast, lunch, dinner, attractions,
accommodation. Money is integer US dollars for the whole group."""

_RULES = """Rules:
1. Change only what the user's message asks for. Constraints that are not mentioned stay as they are, so
   do NOT restate them.
2. Every op except clarify/noop must have "source": the exact words from the user's message it is based on
   (copy them verbatim).
3. Relative budget changes use scale_budget / adjust_budget; never compute the new amount yourself.
4. If the request is vague (e.g. "a bit cheaper" without an amount, or an ambiguous pronoun such as "that one"
   or "it" when no specific item is named), refers to something you cannot find in the itinerary, or is
   contradictory, emit a single clarify op with a short question instead of guessing.
5. A requirement that none of the supported values can express (pool, wifi, vegetarian, ratings, ...) is an
   "unsupported" op; never map it to a different constraint.
6. Locks and exclusions need the user's explicit words ("keep the hotel", "replace the lunch on day 2").
   "Keep the hotel" means lock with field "accommodation" (all nights). Releasing a lock requires explicit
   words ("unlock", "remove the lock"); NEVER silently unlock or drop an active lock just because the user
   asks to replace a locked item — emit the requested exclusion without unlocking so the conflict is caught
   (or clarify the conflict). Phrases like "looks good" or "everything else stays the same" mean no change
   (noop), NOT locking all slots.
7. In the first request, requirements phrased as preferences ("we prefer entire rooms", "we'd like Chinese
   food") are hard constraints, as in TravelPlanner.
8. If the input contains "given_trip", the trip frame is already known: do not emit set_trip and do not ask
   about origin, destination, dates or party size."""

INCREMENTAL_SYSTEM = f"""You maintain the constraint state of a travel-planning dialogue. Given the current
validated state, the itinerary the user is looking at and the user's new message, propose the minimal list
of update operations. Reply with one JSON object {{"ops": [...]}} and nothing else.

Operations:
- {{"op": "set_trip", "org": str, "dest": str, "days": int, "dates": ["YYYY-MM-DD", ...], "people_number": int,
   "source": str}}   only when the current state is null (first request)
- {{"op": "set_budget", "value": int, "source": str}}
- {{"op": "scale_budget", "factor": float, "source": str}}        "cut the budget by 20%" -> 0.8
- {{"op": "adjust_budget", "delta": int, "source": str}}          "$200 less" -> -200
- {{"op": "add", "type": "house_rule"|"room_type"|"transportation"|"cuisine"|"preference", "value": ...,
   "source": str}}   (cuisine values are added to the current list; add "replace": true to set the list)
- {{"op": "withdraw", "id": "<constraint id>", "source": str}}  or  {{"op": "withdraw", "type": ..., "value": ...,
   "source": str}}
- {{"op": "lock", "field": "<field>", "source": str}} (all days) or {{"op": "lock", "slot": "day2.lunch", ...}}
- {{"op": "unlock", "field"|"slot": ..., "source": str}}  or  {{"op": "unlock", "all": true, "source": str}}
- {{"op": "exclude", "slot": "day2.lunch", "source": str}}  (the user wants that item replaced)
- {{"op": "clarify", "question": str}}
- {{"op": "unsupported", "text": str, "source": str}}
- {{"op": "noop"}}   nothing to change

{_VOCAB}

{_RULES}

Example. State: budget c1=1000, transportation c2="no self-driving"; itinerary day1.accommodation and
day2.accommodation = "accommodation_17". Message: "Reduce the budget by 20% and keep this hotel." ->
{{"ops": [{{"op": "scale_budget", "factor": 0.8, "source": "Reduce the budget by 20%"}},
          {{"op": "lock", "field": "accommodation", "source": "keep this hotel"}}]}}"""

FULL_HISTORY_SYSTEM = f"""You read a whole travel-planning dialogue and write down the complete set of
requirements that are in force after the LAST user message. Later messages override earlier ones; requirements
that were never withdrawn stay in force. Reply with one JSON object and nothing else:

{{"trip": {{"org": str, "dest": str, "days": int, "dates": ["YYYY-MM-DD", ...], "people_number": int, "source": str}},
 "budget": {{"value": int, "source": str}} or null,
 "constraints": [{{"type": "house_rule"|"room_type"|"transportation"|"cuisine"|"preference", "value": ...,
                  "turn": int, "source": str}}],
 "locks": [{{"field": "<field>" or "slot": "day<n>.<field>", "turn": int, "source": str}}],
 "exclusions": [{{"slot": "day<n>.<field>" or "field": "<field>", "turn": int, "source": str}}],
 "unsupported": [{{"text": str, "turn": int, "source": str}}],
 "clarify": [str]}}

"turn" is the number of the user message that introduced the item; "source" copies that message's words.
The budget is the final amount after every change (e.g. $1,000 then "20% less" -> 800). Items the user
asked to replace in an earlier turn stay excluded. "clarify" lists questions only for problems in the
LAST message (vague, contradictory, or referring to something not in the itinerary); leave it empty otherwise.

{_VOCAB}

{_RULES}"""

REPAIR_HINT = ("Your previous reply could not be applied:\n{errors}\nReply again with corrected JSON only, "
               "following the same format.")
