"""STATE_RECONSTRUCTION tool: follow aliases to evidence for resources whose state is still unknown.

Some resources are known only from a workflow event that names them by an alias: the catalog row
"linked export_1842 (NST-2026-0718-1842)" gives a statement number, "object_19 (delivery_confirmation_19.pdf)"
a file name, "tombstone_17 (user_17)" a customer key. No evidence file prints the resource id, so the
id-based sources never connect them, yet the alias does appear in evidence (a console listing, a
customer statement, a registry screen). This tool follows those aliases, in two steps:

1. ACTION SELECTION. Deterministic code finds the pivots (resource, alias) that have hits in
   evidence inside the case window and builds a small menu. A reader chooses which pivots to follow
   (at most MAX_PIVOTS). The fixed workflow follows them in a fixed order; a model may choose instead.
2. READING. For every followed pivot the code extracts short snippets around the alias and the reader
   classifies each one with a closed vocabulary: PRESENT, ABSENT, REDACTED, ANONYMIZED, NOT_ABOUT_RESOURCE,
   UNCLEAR. The fixed workflow uses rules; a model may read snippets the rules cannot.

What a model can and cannot do here (the bound):
* it only picks menu ids and vocabulary words; anything else is discarded;
* it never sees personal identifiers: snippets are sanitized, injected sentences removed, and a snippet
  that looks like an injection is not sent at all;
* exposure (which identifiers a record still shows) is computed by code from the snippet text, never
  trusted from the model;
* a snippet that carries another person's identifiers and none of the subject's is dropped by code;
* the result is stored as an ordinary sighting citing the evidence file, so reconstruction, the
  policy rules, the planner and the completion gate stay deterministic and decide what it means;
* a model failure, refusal or invalid reply leaves the resource unknown, which the gate then reports.
"""

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import guardrails
from input_schema import EvidenceFile, normalize_email
from state import CaseState, EvidenceKind, ResourceState, ToolContext
from tools import reconstruction
from tools.policy import RuleBook
from tools.identity import normalize_phone
from tools.sources.base import ABSENT, EMAIL, PHONE, PRESENT, UNKNOWN, Sighting, in_window, scan_text

MAX_PIVOTS = 3  # pivots followed per case
MAX_FILES_PER_PIVOT = 4
MAX_SNIPPETS_PER_FILE = 2
MAX_SNIPPETS = 8  # per case, across all followed pivots
CONTEXT_LINES = 2
MAX_LINE_CHARS = 240

PRESENT_, ABSENT_, REDACTED, ANONYMIZED, NOT_ABOUT, UNCLEAR = (
    "PRESENT", "ABSENT", "REDACTED", "ANONYMIZED", "NOT_ABOUT_RESOURCE", "UNCLEAR")
READINGS = (PRESENT_, ABSENT_, REDACTED, ANONYMIZED, NOT_ABOUT, UNCLEAR)

_ALIAS = re.compile(r"\(([^()]{3,80})\)")
_FILENAME = re.compile(r"\.[A-Za-z0-9]{2,5}$")
_USER_KEY = re.compile(r"^user_\d+$")
_USER_IN_TEXT = re.compile(r"\buser_\d+\b")
_NOT_FOUND = re.compile(r"\b(not found|no results?|404|does not exist|no such)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Pivot:
    pid: str
    resource_id: str
    category: str
    system_id: str
    kind: str  # filename | user_key | reference
    rule: str  # what deletion_rules.csv requires of this category, for the reader
    alias: str
    files: Tuple[str, ...]  # evidence ids whose text mentions the alias inside the case window
    origins: Tuple[str, ...] = ()  # manifest origin of each of those files


@dataclass(frozen=True)
class Snippet:
    sid: str
    pivot_id: str
    file_id: str
    kind: EvidenceKind
    observed_at: object
    text: str
    subject_identifiers: Tuple[Tuple[str, str], ...]  # direct identifiers of the subject printed in the snippet
    mentions_subject: bool
    mentions_other: bool


class Reader:
    """Chooses pivots and reads snippets. Subclasses may call a model; this base is the fixed workflow."""

    name = "rules"

    def choose(self, pivots: Sequence[Pivot]) -> Optional[List[str]]:
        return None  # None: use the default order

    def read(self, pivots: Dict[str, Pivot], snippets: Sequence[Snippet]) -> Dict[str, str]:
        return {s.sid: read_with_rules(pivots[s.pivot_id], s) for s in snippets}


def pivot_kind(alias: str) -> str:
    if _USER_KEY.match(alias):
        return "user_key"
    return "filename" if _FILENAME.search(alias) else "reference"


def aliases_for(ctx: ToolContext, resource_id: str) -> List[str]:
    """Aliases the catalog gives a resource: the parenthesised name in its link events, other than its own id."""
    found: List[str] = []
    for event in ctx.dataset.activity:
        if event.resource_id != resource_id or event.event_type != "LINK_RESOURCE_IDENTITY":
            continue
        for alias in _ALIAS.findall(event.details):
            alias = alias.strip()
            if alias and alias != resource_id and alias not in found:
                found.append(alias)
    return found


def read_with_rules(pivot: Pivot, snippet: Snippet) -> str:
    """The fixed reading rules. Anything they do not recognise is UNCLEAR, never guessed."""
    text = snippet.text.lower()
    if _NOT_FOUND.search(snippet.text):
        return ABSENT_
    if pivot.category == "ACCOUNT_TOMBSTONE":
        if snippet.subject_identifiers:
            return PRESENT_  # the stable reference may stay, but this one still prints direct identifiers
        return REDACTED if pivot.kind == "user_key" and "reference" in text else UNCLEAR
    alias_lines = [line for line in snippet.text.splitlines() if pivot.alias.lower() in line.lower()]
    if pivot.kind == "filename":
        listed = any("|" in line for line in alias_lines) or "detail panel" in text
        return PRESENT_ if listed else UNCLEAR
    if pivot.kind == "reference":
        return PRESENT_ if snippet.mentions_subject else UNCLEAR
    return UNCLEAR


class _TextCache:
    """Evidence text per file, read once per dataset (documents and screenshots come from the extractor)."""

    def __init__(self):
        self._texts: Dict[Tuple[int, str], str] = {}

    def text(self, ctx: ToolContext, item: EvidenceFile) -> str:
        key = (id(ctx.dataset), item.file_id)
        if key not in self._texts:
            try:
                kind = ctx.evidence.kind_of(item)
                if kind in (EvidenceKind.DOCUMENT, EvidenceKind.IMAGE):
                    self._texts[key] = ctx.evidence.extract_text(item.file_id)
                else:
                    self._texts[key] = ctx.evidence.read_text(item.file_id)
            except Exception:  # unreadable files are already reported by the gathering tools
                self._texts[key] = ""
        return self._texts[key]


def _blocks(text: str, alias: str) -> List[str]:
    lines = text.splitlines()
    needle = alias.lower()
    blocks: List[str] = []
    covered: set = set()
    for i, line in enumerate(lines):
        if needle in line.lower() and i not in covered:
            lo, hi = max(0, i - CONTEXT_LINES), min(len(lines), i + CONTEXT_LINES + 1)
            covered.update(range(lo, hi))
            blocks.append("\n".join(l[:MAX_LINE_CHARS] for l in lines[lo:hi]))
            if len(blocks) >= MAX_SNIPPETS_PER_FILE:
                break
    return blocks


def _identifiers(state: CaseState, text: str) -> Tuple[Tuple[Tuple[str, str], ...], bool, bool]:
    """(subject direct identifiers printed, mentions the subject, mentions someone else) for a snippet."""
    profile = state.identity
    phones = {normalize_phone(p) for p in profile.phones}
    subject: set = set()
    other = False
    for kind, value in scan_text(text):
        mine = (kind == EMAIL and normalize_email(value) in profile.emails) or (kind == PHONE and value in phones)
        if mine:
            subject.add((kind, normalize_email(value) if kind == EMAIL else value))
        else:
            other = True
    users = set(_USER_IN_TEXT.findall(text))
    mentions_subject = bool(subject) or bool(users & set(profile.user_ids))
    return tuple(sorted(subject)), mentions_subject, other or bool(users - set(profile.user_ids))


def discover(state: CaseState, ctx: ToolContext, cache: _TextCache, open_resources: Sequence[ResourceState]) -> List[Pivot]:
    """Pivots with at least one hit in evidence inside the case window, in a fixed order."""
    pivots: List[Pivot] = []
    items = [i for i in ctx.evidence.readable() if in_window(state, i.captured_at)]
    rules = RuleBook(ctx.dataset.rules)
    for res in sorted(open_resources, key=lambda r: r.resource_id):
        for alias in aliases_for(ctx, res.resource_id):
            files = tuple(i.file_id for i in items if alias.lower() in cache.text(ctx, i).lower())
            if files:
                rule = rules.rule_for(res.category)
                pivots.append(Pivot(f"P{len(pivots) + 1}", res.resource_id, res.category, res.system_id,
                                    pivot_kind(alias), f"{rule.required_action}: {rule.condition}" if rule else "",
                                    alias, files[:MAX_FILES_PER_PIVOT],
                                    tuple(i.origin for i in items if i.file_id in files[:MAX_FILES_PER_PIVOT])))
    return pivots


def snippets_for(state: CaseState, ctx: ToolContext, cache: _TextCache, chosen: Sequence[Pivot]) -> List[Snippet]:
    items = ctx.evidence.readable()
    by_id = {i.file_id: i for i in items}
    snippets: List[Snippet] = []
    for pivot in chosen:
        for file_id in pivot.files:
            item = by_id[file_id]
            for block in _blocks(cache.text(ctx, item), pivot.alias):
                if guardrails.detect_injection(block):
                    flag = f"investigator: possible prompt injection in {file_id}, snippet not used"
                    if flag not in state.security_flags:
                        state.security_flags.append(flag)
                    continue
                ids, mine, other = _identifiers(state, block)
                if other and not mine:
                    continue  # someone else's record: never attributed to the subject
                snippets.append(Snippet(f"S{len(snippets) + 1}", pivot.pid, file_id, ctx.evidence.kind_of(item),
                                        item.captured_at, block, ids, mine, other))
    return snippets


def sighting_for(pivot: Pivot, snippet: Snippet, reading: str) -> Optional[Sighting]:
    """The ordinary sighting a validated reading stands for (None when the reading says nothing about the record)."""
    if reading not in (PRESENT_, ABSENT_, REDACTED, ANONYMIZED):
        return None
    flags = {}
    identifiers: Tuple[Tuple[str, str], ...] = ()
    if reading in (REDACTED, ANONYMIZED):
        flags["treatment"] = "redacted" if reading == REDACTED else "anonymized"
    elif reading == PRESENT_ and snippet.subject_identifiers:
        flags["treatment"] = "identifiable"
        identifiers = snippet.subject_identifiers
    return Sighting(
        ref=snippet.file_id, kind=snippet.kind, source="investigator", system_id=pivot.system_id,
        resource_id=pivot.resource_id, category=pivot.category,
        presence=ABSENT if reading == ABSENT_ else PRESENT, store=f"alias:{pivot.alias}", role="lookup",
        observed_at=snippet.observed_at, identifiers=identifiers if identifiers else (),
        flags=tuple(sorted(flags.items())))


def make_tool(reader: Optional[Reader] = None):
    """STATE_RECONSTRUCTION tool; place it right after reconstruct_state. `reader` defaults to the fixed rules."""
    reader = reader or Reader()
    cache = _TextCache()

    def investigate(state: CaseState, ctx: ToolContext) -> None:
        open_resources = [r for r in state.resources if r.presence == UNKNOWN]
        if not open_resources:
            return
        pivots = discover(state, ctx, cache, open_resources)
        if not pivots:
            return
        picked = reader.choose(pivots)  # None: the fixed order; otherwise only valid menu ids count
        valid = {p.pid for p in pivots}
        chosen_ids = [p.pid for p in pivots] if picked is None else [pid for pid in dict.fromkeys(picked) if pid in valid]
        chosen_ids = chosen_ids[:MAX_PIVOTS]  # a model that follows nothing leaves the resources unknown: the gate reports them
        by_pid = {p.pid: p for p in pivots}
        chosen = [by_pid[pid] for pid in chosen_ids]
        snippets = snippets_for(state, ctx, cache, chosen)[:MAX_SNIPPETS]
        readings = reader.read(by_pid, snippets) if snippets else {}
        added = 0
        for s in snippets:
            reading = readings.get(s.sid, UNCLEAR)
            reading = reading if reading in READINGS else UNCLEAR
            pivot = by_pid[s.pivot_id]
            note = f"INVESTIGATOR {pivot.resource_id}: followed '{pivot.alias}' ({pivot.kind}) into {s.file_id}, reads {reading} [{reader.name}]"
            if note not in state.notes:
                state.notes.append(note)
            sighting = sighting_for(pivot, s, reading)
            if sighting is not None and state.add_observation(sighting.to_observation()):
                added += 1
        if added:
            reconstruction.rebuild(state, ctx)

    return investigate
