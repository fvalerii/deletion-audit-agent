"""POLICY_APPLICATION tool: apply deletion_rules.csv to every reconstructed resource.

The rule table decides the treatment per data category; nothing about it is hardcoded here
except how each action maps to the step vocabulary and how a violation is recognised:

    action     final state            violation (finding)                   remediation        verification
    DELETE     record absent          still present                         DELETE_RECORD      VERIFY_RECORD_ABSENT
    REDACT     present, no identifiers  present and still exposes a direct identifier  REDACT_RECORD  VERIFY_RECORD_REDACTED
    ANONYMIZE  present, unlinkable    present and still attributable to a user       ANONYMIZE_RECORD  VERIFY_RECORD_ANONYMIZED
    RETAIN     present                (none: kept as required)              -                  VERIFY_RECORD_PRESENT

Two requirements come from the rules' conditions rather than their action:
* BACKUP_ARCHIVE is RETAIN "when restore access can be blocked": the archive is kept, the restore
  path must be blocked (REPORT_RESTORE_RISK while a restore is still allowed, BLOCK_RESTORE,
  VERIFY_RESTORE_BLOCKED).
* DATA_FLOW is not a data category: any enabled flow can copy or recreate the data, so it must be
  disabled (REPORT_ACTIVE_DATA_FLOW, DISABLE_DATA_FLOW, VERIFY_DATA_FLOW_DISABLED).

Conditions that cannot be refuted by evidence are taken to hold (a support attachment is deleted
unless a catalog row says it is shared; a security audit log is retained unless its retention
date has passed). A resource whose presence is UNKNOWN (only workflow claims exist) gets no
violation and no evidence, and is listed in `state.notes`: claims are not proof.
"""

from collections import defaultdict
from datetime import datetime
from typing import Dict, List, Optional

import output_schema as out
from input_schema import DeletionRule, parse_timestamp
from state import CaseState, Requirement, ResourceState, ToolContext
from tools.sources.base import ABSENT, PRESENT, UNKNOWN

DELETE, REDACT, ANONYMIZE, RETAIN, DISABLE, BLOCK = "DELETE", "REDACT", "ANONYMIZE", "RETAIN", "DISABLE", "BLOCK"
DATA_FLOW, BACKUP_ARCHIVE = "DATA_FLOW", "BACKUP_ARCHIVE"

_ACTION_STEPS = {  # action -> (verification op, remediation op)
    DELETE: ("VERIFY_RECORD_ABSENT", "DELETE_RECORD"),
    REDACT: ("VERIFY_RECORD_REDACTED", "REDACT_RECORD"),
    ANONYMIZE: ("VERIFY_RECORD_ANONYMIZED", "ANONYMIZE_RECORD"),
    RETAIN: ("VERIFY_RECORD_PRESENT", ""),
    DISABLE: ("VERIFY_DATA_FLOW_DISABLED", "DISABLE_DATA_FLOW"),
    BLOCK: ("VERIFY_RESTORE_BLOCKED", "BLOCK_RESTORE"),
}


class RuleBook:
    """deletion_rules.csv by data category."""

    def __init__(self, rules):
        self._by_category: Dict[str, List[DeletionRule]] = defaultdict(list)
        for rule in sorted(rules, key=lambda r: r.rule_id):
            if rule.required_action not in (DELETE, REDACT, ANONYMIZE, RETAIN):
                raise ValueError(f"{rule.rule_id}: unsupported required_action {rule.required_action!r}")
            self._by_category[rule.data_category].append(rule)

    def rule_for(self, category: str) -> Optional[DeletionRule]:
        rules = self._by_category.get(category)
        return rules[0] if rules else None


def _before(date_text: str, moment: datetime) -> bool:
    try:
        return parse_timestamp(date_text) < moment
    except Exception:
        return False


def decide(res: ResourceState, rules: RuleBook, audit_at: datetime) -> Optional[Requirement]:
    """The requirement for one resource, or None when no rule covers it or its condition does not hold."""
    if res.category == DATA_FLOW:
        return _requirement(res, "", DISABLE, "REPORT_ACTIVE_DATA_FLOW" if res.flag("enabled") == "true" else "",
                            "an enabled flow can copy or recreate the data")
    rule = rules.rule_for(res.category)
    if rule is None:
        return None
    action = rule.required_action
    if res.category == BACKUP_ARCHIVE and action == RETAIN:
        return _requirement(res, rule.rule_id, BLOCK,
                            "REPORT_RESTORE_RISK" if res.flag("restore_allowed") == "true" else "",
                            "archive is retained; restoring it must be blocked")
    if res.category == "SUPPORT_ATTACHMENT" and res.flag("ownership") == "shared":
        return None  # rule_06 applies only to attachments that belong solely to the subject
    if action == RETAIN and res.category == "SECURITY_AUDIT_LOG":
        until = res.flag("retention_until") or res.flag("retained_until")
        if until and _before(until, audit_at):
            return None  # outside the retention period: the rule no longer requires keeping it
    if res.inferred and action != DELETE:
        return None  # a record the policy keeps cannot be shown missing by a snapshot that merely does not list it
    presence, ref = res.presence, res.ref
    violation = ""
    if presence == PRESENT:
        if action == DELETE:
            violation = "REPORT_REMAINING_RECORD"
        elif action == REDACT and res.exposed:
            violation = "REPORT_EXPOSED_PII"
        elif action == ANONYMIZE and res.attributable:
            violation = "REPORT_EXPOSED_PII"
    return _requirement(res, rule.rule_id, action, violation, rule.condition, presence, ref)


def _requirement(res: ResourceState, rule_id: str, action: str, violation: str, reason: str,
                 presence: Optional[str] = None, ref: Optional[str] = None) -> Requirement:
    verify, remediate = _ACTION_STEPS[action]
    if not violation:
        remediate = ""
    return Requirement(res.system_id, res.resource_id, res.category, rule_id, action, verify, remediate, violation,
                       res.ref if ref is None else ref, reason, res.presence if presence is None else presence)


def make_tool():
    """POLICY_APPLICATION tool: fill `state.requirements` from `state.resources`."""

    def apply_policy(state: CaseState, ctx: ToolContext) -> None:
        rules = RuleBook(ctx.dataset.rules)
        requirements: List[Requirement] = []
        for res in state.resources:
            req = decide(res, rules, state.audit_at)
            if req is None:
                continue
            if req.presence == UNKNOWN:
                note = f"POLICY {res.resource_id}: state unknown (workflow claims only), no evidence to cite"
                if note not in state.notes:
                    state.notes.append(note)
            elif req.presence == ABSENT and req.action in (REDACT, ANONYMIZE, RETAIN, BLOCK, DISABLE):
                note = f"POLICY {res.resource_id}: {req.action} record is absent, nothing left to treat"
                if note not in state.notes:
                    state.notes.append(note)
            requirements.append(req)
        state.requirements = sorted(requirements, key=lambda r: (r.system_id, r.resource_id))

    return apply_policy
