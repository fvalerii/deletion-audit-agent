"""Shared model for the source-specific evidence tools.

Every source (logs, JSON/TXT records, SQL snapshots, documents, images, ...) owns the
rules for reading its own files and turns what it finds into the same neutral fact, a
`Sighting`: "in this file, resource R of system S was present/absent, with these
identifiers and flags". Nothing here applies policy; deciding what a sighting means
(is it a violation? is it retained?) belongs to the later reconstruction and policy
stages, so a new source only has to learn to read its own format.

A source implements `Source.parse(evidence, item) -> Parsed`. `make_tool(source)` wraps it
in an EVIDENCE_GATHERING tool that, for each sweep:
  1. parses every usable file of the source's kinds once (cached),
  2. keeps the sightings that tie to the subject through an identifier or a resource
     already linked to the subject (names alone never match),
  3. records them as Observations citing the file, and
  4. feeds the identifiers and resources found in them back through
     `state.learn_identity`, which makes the orchestrator sweep again.

Absence is only ever claimed from a *complete listing* (`Listing`): a store snapshot that
enumerates its whole collection. A resource linked to the subject and missing from such a
listing yields an ABSENT sighting citing that file. An explicit "not found" answer in a
lookup or log is an ABSENT sighting too.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple

from input_schema import EvidenceFile, normalize_email
from state import CaseState, EvidenceAccess, EvidenceKind, IdentityProfile, Observation, ToolContext
from tools.identity import normalize_phone

PRESENT, ABSENT, UNKNOWN = "PRESENT", "ABSENT", "UNKNOWN"  # UNKNOWN: a claim that does not establish state

EMAIL, PHONE, HASH, USER, NAME = "email", "phone", "email_hash", "user_id", "name"
DIRECT_IDENTIFIERS = (EMAIL, PHONE, HASH, NAME)  # what a redaction or anonymization must remove (user_id may stay)

# resource id prefix -> (system_id that holds it, default deletion_rules data_category)
RESOURCE_PREFIXES: Dict[str, Tuple[str, str]] = {
    "account": ("account_service", "USER_PROFILE"),
    "search": ("search_service", "SEARCH_INDEX_ENTRY"),
    "analytics": ("analytics_platform", "ANALYTICS_PROFILE"),
    "support": ("support_platform", "SUPPORT_MESSAGE"),
    "export": ("export_service", "USER_EXPORT"),
    "backup": ("backup_service", "BACKUP_ARCHIVE"),
    "audit_record": ("security_service", "SECURITY_AUDIT_LOG"),
    "data_flow": ("integration_service", "DATA_FLOW"),
    "tombstone": ("identity_service", "ACCOUNT_TOMBSTONE"),
    "cache": ("cache_service", "CACHE_ENTRY"),
    "marketing": ("marketing_platform", "MARKETING_PROFILE"),
    "legal_hold": ("legal_service", "LEGAL_HOLD_RECORD"),
    "email_delivery": ("email_delivery_service", "EMAIL_DELIVERY_LOG"),
    "object": ("object_storage", "SUPPORT_ATTACHMENT"),
}

_RESOURCE = re.compile(r"^([a-z]+(?:_[a-z]+)*)_(\d+)$")
_RESOURCE_IN_TEXT = re.compile(r"\b([a-z]+(?:_[a-z]+)*_\d+)\b")
_EMAIL = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"\+\d[\d\s().-]{6,}\d")
_HASH = re.compile(r"^[0-9a-fA-F]{64}$")
_USER = re.compile(r"^user_\d+$")


def resource_prefix(resource_id: str) -> Optional[str]:
    m = _RESOURCE.match(resource_id or "")
    return m.group(1) if m and m.group(1) in RESOURCE_PREFIXES else None


def is_resource_id(value: str) -> bool:
    return resource_prefix(value) is not None


def system_for(resource_id: str) -> str:
    prefix = resource_prefix(resource_id)
    return RESOURCE_PREFIXES[prefix][0] if prefix else ""


def category_for(resource_id: str) -> str:
    prefix = resource_prefix(resource_id)
    return RESOURCE_PREFIXES[prefix][1] if prefix else ""


def resources_in_text(text: str) -> List[str]:
    return sorted({m for m in _RESOURCE_IN_TEXT.findall(text or "") if is_resource_id(m)})


def classify_value(value: object) -> Optional[Tuple[str, str]]:
    """(kind, normalized value) for a value that looks like an email, phone, hash or user id."""
    if not isinstance(value, str):
        return None
    v = value.strip()
    if not v or v.lower() in ("null", "none", "[redacted]"):
        return None
    if _USER.match(v):
        return USER, v
    if _HASH.match(v):
        return HASH, v.lower()
    if "@" in v and " " not in v:
        return EMAIL, normalize_email(v)
    digits = re.sub(r"\D", "", v)
    if re.fullmatch(r"\+?[\d\s().-]+", v) and len(digits) >= 7:
        return PHONE, normalize_phone(v)
    return None


def scan_text(text: str) -> List[Tuple[str, str]]:
    """Emails and phone numbers written inside free text (messages, excerpts, document text)."""
    found = [(EMAIL, normalize_email(m)) for m in _EMAIL.findall(text or "")]
    found += [(PHONE, normalize_phone(m)) for m in _PHONE.findall(text or "")]
    return found


def mask_identifiers(text: str) -> str:
    """Replace printed emails and phone numbers with placeholders (what a model may see of a record)."""
    return _PHONE.sub("[phone]", _EMAIL.sub("[email]", text or ""))


def parse_bool(value: object) -> Optional[str]:
    """'true' or 'false' for the many spellings sources use, else None."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int) and value in (0, 1):
        return "true" if value else "false"
    if isinstance(value, str) and value.strip().lower() in ("true", "false", "1", "0", "yes", "no"):
        return "true" if value.strip().lower() in ("true", "1", "yes") else "false"
    return None


@dataclass(frozen=True)
class Sighting:
    """One resource-level fact read from one piece of evidence."""

    ref: str  # file_id (the evidence id a step would cite)
    kind: EvidenceKind
    source: str  # tool that read it
    system_id: str
    resource_id: str
    category: str  # a deletion_rules data_category, or DATA_FLOW, or "" when the source cannot tell
    presence: str  # PRESENT | ABSENT | UNKNOWN
    store: str = ""  # table / collection / log stream inside the file
    role: str = ""  # primary | replica | snapshot | lookup | log ...
    observed_at: Optional[datetime] = None
    identifiers: Tuple[Tuple[str, str], ...] = ()  # sorted (kind, value)
    links: Tuple[str, ...] = ()  # other resource ids the record points at
    keys: Tuple[Tuple[str, str], ...] = ()  # identifiers the lookup was keyed by: they tie the sighting to a subject
    # but are not contents of the record (a 404 lookup echoes its key), so they never count as exposed
    flags: Tuple[Tuple[str, str], ...] = ()  # sorted source-stated facts: enabled, restore_allowed, treatment, ...

    @property
    def exposed(self) -> FrozenSet[str]:
        """Direct identifier kinds present on the record."""
        return frozenset(k for k, _ in self.identifiers if k in DIRECT_IDENTIFIERS)

    def flag(self, name: str, default: str = "") -> str:
        return dict(self.flags).get(name, default)

    def values(self, kind: str) -> FrozenSet[str]:
        return frozenset(v for k, v in self.identifiers if k == kind)

    def key_values(self, kind: str) -> FrozenSet[str]:
        return frozenset(v for k, v in self.keys if k == kind)

    def to_observation(self) -> Observation:
        data = {
            "system": self.system_id, "resource": self.resource_id, "category": self.category,
            "presence": self.presence, "store": self.store, "role": self.role,
            "at": self.observed_at.isoformat() if self.observed_at else "",
            "links": "|".join(self.links),
        }
        for kind in sorted({k for k, _ in self.identifiers}):
            data[f"id:{kind}"] = "|".join(sorted(v for k, v in self.identifiers if k == kind))
        for kind in sorted({k for k, _ in self.keys}):
            data[f"key:{kind}"] = "|".join(sorted(v for k, v in self.keys if k == kind))
        for name, value in self.flags:
            data[f"flag:{name}"] = value
        fact = f"{self.presence.lower()} {self.resource_id} in {self.store or self.system_id}"
        return Observation(self.ref, self.kind, self.source, fact, tuple(sorted(data.items())))

    @classmethod
    def from_observation(cls, obs: Observation) -> "Sighting":
        d = dict(obs.data)
        ids = tuple(sorted(
            (k[3:], v) for k, vals in d.items() if k.startswith("id:") for v in vals.split("|") if v
        ))
        keys = tuple(sorted(
            (k[4:], v) for k, vals in d.items() if k.startswith("key:") for v in vals.split("|") if v
        ))
        flags = tuple(sorted((k[5:], v) for k, v in d.items() if k.startswith("flag:")))
        at = datetime.fromisoformat(d["at"]) if d.get("at") else None
        return cls(obs.ref, obs.kind, obs.tool, d["system"], d["resource"], d["category"], d["presence"],
                   d["store"], d["role"], at, ids, tuple(x for x in d["links"].split("|") if x), keys, flags)


def make_sighting(
    item: EvidenceFile, kind: EvidenceKind, source: str, resource_id: str, *,
    system_id: str = "", category: str = "", presence: str = PRESENT, store: str = "", role: str = "",
    observed_at: Optional[datetime] = None,
    identifiers: Iterable[Tuple[str, str]] = (), links: Iterable[str] = (), flags: Iterable[Tuple[str, str]] = (),
    keys: Iterable[Tuple[str, str]] = (),
) -> Sighting:
    """Build a sighting, filling system and category from the resource id when the source does not say."""
    return Sighting(
        ref=item.file_id, kind=kind, source=source,
        system_id=system_id or system_for(resource_id), resource_id=resource_id,
        category=category or category_for(resource_id), presence=presence, store=store, role=role,
        observed_at=observed_at or item.captured_at,
        identifiers=tuple(sorted(set(identifiers))),
        links=tuple(sorted({x for x in links if x and x != resource_id})),
        keys=tuple(sorted(set(keys))),
        flags=tuple(sorted((k, v) for k, v in dict(flags).items() if v is not None)),
    )


@dataclass(frozen=True)
class Listing:
    """A store snapshot that enumerates its whole collection, so absence from it is meaningful."""

    ref: str
    kind: EvidenceKind
    source: str
    system_id: str
    categories: FrozenSet[str]  # what the collection holds; a resource of another category is not expected in it
    store: str
    role: str
    observed_at: datetime
    members: FrozenSet[str]


@dataclass(frozen=True)
class Parsed:
    sightings: Tuple[Sighting, ...] = ()
    listings: Tuple[Listing, ...] = ()


class Source:
    """Reads one kind of evidence. Subclasses set `name` and `kinds` and implement `parse`."""

    name = ""
    kinds: Tuple[EvidenceKind, ...] = ()

    def parse(self, evidence: EvidenceAccess, item: EvidenceFile) -> Parsed:
        raise NotImplementedError


def match_reasons(profile: IdentityProfile, s: Sighting) -> List[Tuple[str, str]]:
    """Why a sighting belongs to the subject. Names never count: several people can share one."""
    reasons: List[Tuple[str, str]] = []
    phones = {normalize_phone(p) for p in profile.phones}
    for kind, value in (*s.identifiers, *s.keys):
        if (
            (kind == EMAIL and value in profile.emails)
            or (kind == USER and value in profile.user_ids)
            or (kind == HASH and value in profile.email_hashes)
            or (kind == PHONE and normalize_phone(value) in phones)
        ):
            reasons.append((kind, value))
    for rid in (s.resource_id, *s.links):
        if rid in profile.resource_ids:
            reasons.append(("resource_id", rid))
    return reasons


def learned_from(s: Sighting) -> IdentityProfile:
    """Identifiers and resources a matched sighting adds to the subject (names are not carried over)."""
    return IdentityProfile(
        user_ids=s.values(USER) | s.key_values(USER), emails=s.values(EMAIL) | s.key_values(EMAIL),
        phones=s.values(PHONE) | s.key_values(PHONE), email_hashes=s.values(HASH) | s.key_values(HASH),
        resource_ids=frozenset({s.resource_id, *s.links}),
    )


def make_tool(source: Source):
    """Wrap a Source as an EVIDENCE_GATHERING tool. Parsed files are cached per dataset."""
    cache: Dict[Tuple[int, str], Parsed] = {}

    def parsed(ctx: ToolContext, item: EvidenceFile) -> Parsed:
        key = (id(ctx.dataset), item.file_id)
        if key not in cache:
            cache[key] = source.parse(ctx.evidence, item)
        return cache[key]

    def gather(state: CaseState, ctx: ToolContext) -> None:
        for kind in source.kinds:
            for item in ctx.evidence.readable(kind):
                try:
                    result = parsed(ctx, item)
                except Exception as exc:  # one unreadable file must not hide the rest
                    message = f"{source.name}/{item.file_id}: {exc}"
                    if message not in state.errors:  # every sweep re-reads the file; report it once
                        state.errors.append(message)
                    continue
                for s in result.sightings:
                    _consider(state, s)
                for listing in result.listings:
                    _check_absence(state, listing)

    gather.__name__ = f"gather_{source.name}"
    return gather


def _consider(state: CaseState, s: Sighting) -> None:
    if s.observed_at and not in_window(state, s.observed_at):
        return  # outside [requested_at, audit_at]: later is never usable, earlier belongs to an older request
    if not match_reasons(state.identity, s):
        return
    state.add_observation(s.to_observation())
    state.learn_identity(learned_from(s), s.ref)


def _known_categories(state: CaseState, rid: str) -> FrozenSet[str]:
    """Categories earlier sightings gave this resource (a support_ id can be a message or an attachment)."""
    cats = {dict(o.data).get("category") for o in state.observations if dict(o.data).get("resource") == rid}
    return frozenset(c for c in cats if c) or frozenset({category_for(rid)})


def in_window(state: CaseState, moment: datetime) -> bool:
    """Evidence for a case lives between its request and its audit cutoff.

    Anything after audit_at must not change the answer. Anything before requested_at describes
    an older request by the same person (cited evidence in the public samples is always newer
    than the request), so it is not read as the current state.
    """
    return state.request.requested_at <= moment <= state.audit_at


def _check_absence(state: CaseState, listing: Listing) -> None:
    if not in_window(state, listing.observed_at):
        return
    for rid in sorted(state.identity.resource_ids):
        if system_for(rid) != listing.system_id or rid in listing.members:
            continue
        cats = _known_categories(state, rid)
        if listing.categories and not cats & listing.categories:
            continue
        category = sorted(cats & listing.categories)[0] if listing.categories else sorted(cats)[0]
        state.add_observation(Sighting(
            ref=listing.ref, kind=listing.kind, source=listing.source, system_id=listing.system_id,
            resource_id=rid, category=category, presence=ABSENT, store=listing.store,
            role=listing.role, observed_at=listing.observed_at, flags=(("inferred", "listing"),),
        ).to_observation())


def tool_names(sources: Sequence[Source]) -> List[str]:
    return [s.name for s in sources]
