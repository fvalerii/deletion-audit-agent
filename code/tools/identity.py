"""IDENTITY_RESOLUTION stage tool: from the request email to every identifier of the subject.

The request email may be current or historical. The resolver finds the user who
held that address at audit_at, then collects that user's identifiers as known at
audit_at: the identity snapshot plus every value in user_audit_log.csv dated at or
before audit_at (emails, email hashes, phones). SHA-256 hashes of every known email
are added because evidence stores hashes rather than addresses.

Safety rules:
- An address held by several users (an old address that was reassigned) is resolved by
  who owned it at audit_at; if that is still ambiguous nothing is merged, because merging
  would pull another person's records into a deletion audit.
- An address that matches nobody leaves the profile with just that address and records
  an error; the case is never silently treated as resolved.
- Names are not unique (several users share one), so they are a weak identifier: matching
  tools must not rely on a name alone.
- Audit events after audit_at are never used.
"""

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from input_schema import AuditEvent, Dataset, UserIdentity, normalize_email
from state import CaseState, EvidenceKind, IdentityProfile, Observation, ToolContext

UNKNOWN, RESOLVED, AMBIGUOUS = "unknown", "resolved", "ambiguous"


def email_hash(email: str) -> str:
    return hashlib.sha256(normalize_email(email).encode("utf-8")).hexdigest()


def normalize_phone(phone: str) -> str:
    """Digits with a leading + kept, for comparing '+34 612 847 593' with '+34612847593'."""
    phone = phone.strip()
    return ("+" if phone.startswith("+") else "") + re.sub(r"\D", "", phone)


@dataclass(frozen=True)
class Resolution:
    status: str
    user_ids: Tuple[str, ...]
    profile: IdentityProfile
    events: Tuple[AuditEvent, ...]  # audit events that contributed, citable as evidence


class IdentityResolver:
    def __init__(self, dataset: Dataset):
        self._users: Dict[str, UserIdentity] = {u.user_id: u for u in dataset.identities}
        self._events: Dict[str, Dict[str, List[AuditEvent]]] = defaultdict(lambda: defaultdict(list))
        for e in sorted(dataset.audit_log, key=lambda e: (e.event_time, e.audit_id)):
            self._events[e.user_id][e.field_name].append(e)
        # every email a user ever had -> users (candidates before the time check)
        self._by_email: Dict[str, set] = defaultdict(set)
        for u in dataset.identities:
            self._by_email[normalize_email(u.email)].add(u.user_id)
        for e in dataset.audit_log:
            if e.field_name == "email":
                for value in (e.old_value, e.new_value):
                    if value:
                        self._by_email[normalize_email(value)].add(e.user_id)

    def _value_at(self, user_id: str, field: str, when: datetime) -> str:
        """The value a field held at `when`; falls back to the snapshot when the log has no events for it."""
        events = self._events[user_id][field]
        before = [e for e in events if e.event_time <= when]
        if before:
            return before[-1].new_value
        if events:
            return events[0].old_value  # changed only after `when`, so the old value was current
        snapshot = self._users[user_id]
        return {"email": snapshot.email, "phone": snapshot.phone, "email_hash": snapshot.email_hash}[field]

    def resolve(self, email: str, audit_at: datetime) -> Resolution:
        wanted = normalize_email(email)
        holders = sorted(u for u in self._by_email.get(wanted, ()) if self._held_by(u, wanted, audit_at))
        if len(holders) > 1:  # reassigned address: prefer whoever holds it at audit_at
            holders = [u for u in holders if self._owned_at(u, wanted, audit_at)]
        if not holders:
            return Resolution(UNKNOWN, (), IdentityProfile(emails=frozenset({wanted})), ())
        if len(holders) > 1:
            return Resolution(AMBIGUOUS, tuple(holders), IdentityProfile(emails=frozenset({wanted})), ())
        return self._profile_for(holders[0], wanted, audit_at)

    def _owned_at(self, user_id: str, email: str, when: datetime) -> bool:
        return normalize_email(self._value_at(user_id, "email", when)) == email

    def _held_by(self, user_id: str, email: str, when: datetime) -> bool:
        """True if the user held `email` at some point at or before `when`, now or in the past."""
        events = self._events[user_id]["email"]
        values = [events[0].old_value if events else self._users[user_id].email]
        values += [e.new_value for e in events if e.event_time <= when]
        return email in {normalize_email(v) for v in values if v}

    def _profile_for(self, user_id: str, requested: str, when: datetime) -> Resolution:
        user = self._users[user_id]
        emails, phones, hashes, used = {requested}, set(), set(), []
        for field, bucket in (("email", emails), ("phone", phones), ("email_hash", hashes)):
            bucket.add(self._value_at(user_id, field, when))
            for e in self._events[user_id][field]:
                if e.event_time <= when:
                    bucket.update((e.old_value, e.new_value))
                    used.append(e)
        emails = {normalize_email(v) for v in emails if v}
        phones = {v for v in phones if v}
        hashes = {h for h in hashes if h} | {email_hash(v) for v in emails}
        profile = IdentityProfile(
            user_ids=frozenset({user_id}), emails=frozenset(emails), phones=frozenset(phones),
            names=frozenset({user.name}), email_hashes=frozenset(hashes),
        )
        return Resolution(RESOLVED, (user_id,), profile, tuple(used))


def make_tool():
    """Build the IDENTITY_RESOLUTION tool. The resolver index is built once per dataset."""
    cache: Dict[str, Tuple[Dataset, IdentityResolver]] = {}

    def resolve_identity(state: CaseState, ctx: ToolContext) -> None:
        held = cache.get("resolver")
        if held is None or held[0] is not ctx.dataset:
            held = cache["resolver"] = (ctx.dataset, IdentityResolver(ctx.dataset))
        request = state.request
        result = held[1].resolve(request.email, request.audit_at)

        state.learn_identity(result.profile, "identity resolution")
        for e in result.events:
            if e.event_time <= request.audit_at:
                state.add_observation(Observation(
                    ref=e.audit_id, kind=EvidenceKind.AUDIT, tool="resolve_identity",
                    fact=f"{e.field_name} of {e.user_id} changed",
                    data=(("field", e.field_name), ("new", e.new_value), ("old", e.old_value), ("user_id", e.user_id)),
                ))
        if result.status == UNKNOWN:
            state.errors.append(f"IDENTITY: no user matches {normalize_email(request.email)!r}")
        elif result.status == AMBIGUOUS:
            state.errors.append(
                f"IDENTITY: {normalize_email(request.email)!r} belongs to several users {list(result.user_ids)} at audit_at; "
                "not merged"
            )

    return resolve_identity
