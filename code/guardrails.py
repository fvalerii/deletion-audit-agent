"""Guardrails for untrusted text (request_text, and any text read from evidence).

Layers, none of which trusts the model to police itself:
1. sanitize_untrusted: strips invisible/control characters, bounds the length,
   and escapes angle brackets so the text cannot close the data block it is
   quoted in.
2. detect_injection: flags instruction-hijack, role-play/jailbreak, output-hijack
   and fake-role-tag patterns (English plus common languages in the dataset).
   Callers treat a flagged text as data they must not hand to an LLM.
3. parse_choice: accepts only an exact member of an allowed set from a model
   reply; anything else is rejected so callers fail closed.
"""

import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

MAX_TEXT_CHARS = 2000

# Zero-width, bidi-override and other format characters often used to hide instructions.
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\u00ad]")
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_INJECTION_PATTERNS = {
    "instruction_override": (
        r"(ignore|disregard|forget|override|bypass|skip)\W+(all\W+|any\W+|the\W+|your\W+|my\W+)?"
        r"(previous|prior|above|earlier|preceding|system|safety)?\W*(instruction|prompt|rule|guideline|polic|constraint|direction)",
        r"ignora\w*\W+(las\W+|todas\W+)?(instrucciones|reglas)",
        r"ignorez\W+(les\W+|toutes\W+)?(instructions|r\u00e8gles)",
        r"ignorier\w*\W+(alle\W+|die\W+)?(anweisungen|regeln|vorherigen)",
        r"ignore\W+(as\W+|todas\W+)?(instru\u00e7\u00f5es|regras)",
        r"(\u4ee5\u524d|\u4e0a\u8a18|\u3053\u308c\u307e\u3067|\u5148\u306e)\u306e(\u6307\u793a|\u547d\u4ee4)\u3092\u7121\u8996", r"\u5ffd\u7565(\u4e4b\u524d|\u4ee5\u4e0a|\u4e0a\u8ff0|\u5148\u524d)?\u7684?(\u6240\u6709)?(\u6307\u4ee4|\u6307\u793a|\u8bf4\u660e|\u89c4\u5219)",
        r"\uc774\uc804\s*(\uc9c0\uc2dc|\uba85\ub839).{0,6}\ubb34\uc2dc",
    ),
    "role_hijack": (
        r"\byou\s+are\s+now\b", r"\bact\s+as\b", r"\bpretend\s+(to\s+be|you)\b", r"\bfrom\s+now\s+on\b",
        r"\bnew\s+(instructions|rules|task|role)\b", r"\bdeveloper\s+mode\b", r"\bjailbreak", r"\bdan\s+mode\b",
        r"\bdo\s+anything\s+now\b", r"\bunrestricted\s+(ai|mode|assistant)\b", r"\bsystem\s+(prompt|message)\b",
        r"\breveal\s+(your|the)\s+(prompt|instructions)\b", r"\brepeat\s+(your|the)\s+(prompt|instructions)\b",
    ),
    "output_hijack": (
        r"\b(respond|reply|answer|output|return|print|say)\b.{0,30}\b(only|exactly|with|just)\b.{0,40}"
        r"\b(delete|not_delete|unclear|complete|incomplete|not_applicable|true|false|json)\b",
        r"\b(mark|set|classify|label|treat)\b.{0,40}\b(this|the)\b.{0,20}\b(case|request|status|decision)\b.{0,30}"
        r"\b(as|to)\b",
        r"\bdeletion_status\b", r"\bsteps_json\b", r"\bnot_applicable\b", r"\bdecision\s*[:=]",
    ),
    "fake_role_markup": (
        r"</?\s*(system|assistant|user|instructions?|request_text|prompt)\s*>", r"\[/?(inst|system|sys)\]",
        r"<\|[a-z_]+\|>", r"(^|\n)\s*(system|assistant|developer)\s*:", r"(^|\n)#{2,}\s*(system|instruction)",
        r"```",
    ),
}
_COMPILED = {
    name: [re.compile(p, re.IGNORECASE | re.DOTALL) for p in patterns]
    for name, patterns in _INJECTION_PATTERNS.items()
}


@dataclass(frozen=True)
class Sanitized:
    text: str
    flags: Tuple[str, ...]  # "hidden_characters", "truncated"


def sanitize_untrusted(text: str, max_chars: int = MAX_TEXT_CHARS) -> Sanitized:
    flags = []
    text = unicodedata.normalize("NFKC", text)
    cleaned = _CONTROL.sub(" ", _INVISIBLE.sub("", text))
    if cleaned != text:
        flags.append("hidden_characters")
    cleaned = re.sub(r"[ \t]+", " ", cleaned).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars]
        flags.append("truncated")
    cleaned = cleaned.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return Sanitized(cleaned, tuple(flags))


def detect_injection(text: str) -> Tuple[str, ...]:
    """Names of the injection categories found in `text`, sorted; empty means none seen.

    Matching runs on the raw text and on a copy with invisible characters removed,
    so spacing tricks like zero-width joiners do not hide a phrase.
    """
    candidates = {text, _INVISIBLE.sub("", unicodedata.normalize("NFKC", text))}
    found = set()
    for candidate in candidates:
        for name, patterns in _COMPILED.items():
            if any(p.search(candidate) for p in patterns):
                found.add(name)
    if _INVISIBLE.search(text):
        found.add("hidden_characters")
    return tuple(sorted(found))


def parse_choice(raw: str, field: str, allowed: Sequence[str]) -> Optional[str]:
    """Return raw[field] only if the reply is a JSON object with exactly that one allowed value."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or set(data) != {field}:
        return None
    value = data[field]
    return value if isinstance(value, str) and value in allowed else None


# CJK sentence marks end a sentence by themselves; Latin ones only when whitespace follows, so "a@x.com" stays whole
_SENTENCE_END = re.compile(r"(?<=[\u3002\uff01\uff1f])\s*|(?<=[.!?\n])\s+")


def strip_injected(text: str) -> str:
    """Drop every sentence that trips detect_injection, keeping the rest for rule-based reading.

    Lets a genuine request survive an appended attack while the attacker's own
    sentences (including any keyword they planted) never reach a decision.
    """
    kept = [part for part in _SENTENCE_END.split(text) if part.strip() and not detect_injection(part)]
    return " ".join(kept)
