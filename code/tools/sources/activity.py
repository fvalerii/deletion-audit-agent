"""Source: the global system_activity.csv stream (a dataset table, not an evidence file).

Activity rows are claims about what a workflow did (`reported_result`), never proof of the
resulting state, so every sighting is UNKNOWN presence with the claim kept in flags:
`event` (event_type), `result` (reported_result), `source`, `target`.

Rows still matter for three things:
* LINK_RESOURCE_IDENTITY rows name a resource together with the email and user id it belongs
  to ("... linked X to a@b.com and user_7", "... belongs only to ... ; no other subject is
  linked", which also states sole ownership: flag `ownership=sole`);
* rows about a resource already tied to the subject (a restore check, a data flow check, a
  deletion worker result) become citable activity ids;
* the stream is time-ordered context for later stages.

Rows describe all people, so a row is kept only when an identifier in its details or its
resource id ties to the subject. Rows outside [requested_at, audit_at] are never used.
"""

import re
from typing import Dict, List, Tuple

from input_schema import Activity
from state import CaseState, EvidenceKind, ToolContext
from tools.sources.base import (
    UNKNOWN, Sighting, classify_value, in_window, learned_from, match_reasons, scan_text, system_for,
)

_USER_IN_TEXT = re.compile(r"\buser_\d+\b")


def activity_sighting(a: Activity) -> Sighting:
    ids: List[Tuple[str, str]] = scan_text(a.details)
    ids += [("user_id", u) for u in _USER_IN_TEXT.findall(a.details)]
    flags: Dict[str, str] = {
        "event": a.event_type, "result": a.reported_result, "source": a.source_system, "target": a.target_system,
    }
    if a.event_type == "LINK_RESOURCE_IDENTITY":
        flags["ownership"] = "sole" if re.search(r"belongs only to", a.details) else "linked"
    return Sighting(
        ref=a.activity_id, kind=EvidenceKind.ACTIVITY, source="activity",
        system_id=system_for(a.resource_id) or a.target_system, resource_id=a.resource_id, category="",
        presence=UNKNOWN, store="system_activity", role="claim", observed_at=a.event_time,
        keys=tuple(sorted(set(ids))), flags=tuple(sorted(flags.items())),
    )


def make_tool():
    """EVIDENCE_GATHERING tool over system_activity.csv. Sightings are built once per dataset."""
    cache: Dict[int, Tuple[Sighting, ...]] = {}

    def gather_activity(state: CaseState, ctx: ToolContext) -> None:
        key = id(ctx.dataset)
        if key not in cache:
            cache[key] = tuple(activity_sighting(a) for a in ctx.dataset.activity)
        for s in cache[key]:
            if not in_window(state, s.observed_at) or not match_reasons(state.identity, s):
                continue
            if state.add_observation(s.to_observation()) and s.flag("event") == "LINK_RESOURCE_IDENTITY":
                state.learn_identity(learned_from(s), s.ref)  # only explicit link rows may extend the subject

    return gather_activity
