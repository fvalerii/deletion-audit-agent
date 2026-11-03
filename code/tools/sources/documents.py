"""Source: PDF documents and screenshots (evidence/documents, evidence/images).

They are ordinary business artifacts (invoices, support records, handover sheets, internal console
screens), so no verdict is expected from them: the source reads the transcript an extractor produces
(`EvidenceAccess.register_extractor`, see tools/extractors.py) and reports each resource id the
artifact shows, with the contact details printed next to it. With no extractor registered the files
are reported as unreadable (once, in `state.errors`), never skipped silently.

Reading a transcript:
* A resource id on a line is a record that exists (PRESENT). The email addresses, phone numbers and
  user ids on the same line are its contents; in a console, lines under a `Detail panel: <id>` heading
  belong to that resource until another resource appears. In a document that names exactly one resource
  (a ticket attachment, a profile card) every identifier printed on it belongs to that resource.
* A `support_` resource in a document that talks about an attachment is a SUPPORT_ATTACHMENT, otherwise
  a SUPPORT_MESSAGE (the two share an id prefix but fall under different rules).
* State words next to a data flow (enabled / paused / disabled ...) set the `enabled` flag, and a
  "restore ... blocked/allowed" phrase next to a backup sets `restore_allowed`.
* Lines that name no resource (a legal register of user ids, a deleted-account card) yield nothing: a
  sighting needs a resource.
"""

import re
from typing import Dict, List, Optional, Set, Tuple

from input_schema import EvidenceFile
from state import EvidenceAccess, EvidenceKind
from tools.sources.base import USER, Parsed, Sighting, Source, make_sighting, resources_in_text, scan_text

_USER_ID = re.compile(r"\buser_\d+\b")
_DETAIL = re.compile(r"(?i)^detail panel\b[^:]*:\s*(.+)$")
_OFF = re.compile(r"(?i)\b(disabled|paused|stopped|inactive|suspended)\b")
_ON = re.compile(r"(?i)\b(enabled|active|continuous|running)\b")
_RESTORE = re.compile(r"(?i)restore")
_RESTORE_OFF = re.compile(r"(?i)\b(blocked|denied|prevented|disabled)\b")
_RESTORE_ON = re.compile(r"(?i)\b(allowed|permitted|enabled|eligible|available)\b")


def _identifiers(line: str) -> Set[Tuple[str, str]]:
    return set(scan_text(line)) | {(USER, u) for u in _USER_ID.findall(line)}


class DocumentSource(Source):
    name = "documents"
    kinds = (EvidenceKind.DOCUMENT, EvidenceKind.IMAGE)

    def parse(self, evidence: EvidenceAccess, item: EvidenceFile) -> Parsed:
        text = evidence.extract_text(item.file_id)  # EvidenceError when no extractor is registered
        kind = evidence.kind_of(item)
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        mentioned = resources_in_text(text)
        about_attachment = "attachment" in text.lower()

        ids: Dict[str, Set[Tuple[str, str]]] = {r: set() for r in mentioned}
        notes: Dict[str, List[str]] = {r: [] for r in mentioned}
        context: Optional[str] = None
        for line in lines:
            header = _DETAIL.match(line)
            found = resources_in_text(line)
            if header:
                named = resources_in_text(header.group(1))
                context = named[0] if named else None
            elif found:
                context = None
            owners = found or ([context] if context else [])
            for rid in owners:
                ids[rid] |= _identifiers(line)
                notes[rid].append(line)
        if len(mentioned) == 1:  # one record on the whole artifact: everything printed on it describes that record
            ids[mentioned[0]] = _identifiers(text)

        store = item.file_path.rsplit("/", 1)[-1]
        sightings: List[Sighting] = []
        for rid in mentioned:
            category = ""
            flags: List[Tuple[str, str]] = []
            if rid.startswith("support_"):
                category = "SUPPORT_ATTACHMENT" if about_attachment else "SUPPORT_MESSAGE"
            evidence_lines = " ".join(notes[rid])
            if rid.startswith("data_flow_"):
                if _OFF.search(evidence_lines):
                    flags.append(("enabled", "false"))
                elif _ON.search(evidence_lines):
                    flags.append(("enabled", "true"))
            if rid.startswith("backup_") and _RESTORE.search(evidence_lines):
                if _RESTORE_OFF.search(evidence_lines):
                    flags.append(("restore_allowed", "false"))
                elif _RESTORE_ON.search(evidence_lines):
                    flags.append(("restore_allowed", "true"))
            sightings.append(make_sighting(item, kind, self.name, rid, category=category, store=store,
                                           role="document", identifiers=ids[rid], flags=flags))
        return Parsed(tuple(sightings))

