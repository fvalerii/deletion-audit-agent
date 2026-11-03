"""Line normalizer for the log families under dataset/evidence/logs.

Every export wraps the same key=value payload in a different envelope:

    TS level=INFO service=x event=y k=v ...                  plain key=value
    TS [LEVEL] [service] [trace] event: k="v" ...            bracketed
    TS | LEVEL | service | trace | event | k="v" ...         pipe separated
    TS <15>1 node service trace - - level=.. event=".." ..   syslog
    TS requestId=.. level=.. function=.. message="k=\\"v\\"" key=value with a quoted inner payload
    TS {"severity": ..., "event": ..., ...}                  JSON object

parse_line() flattens all of them to (timestamp, fields) with the same field names
(`level`, `service`, `trace_id`, `event`, plus the payload keys). Values the log writes
as null become None. Unparseable lines return None, so a new envelope degrades to
"fewer facts", never to a wrong one.
"""

import json
import re
from datetime import datetime
from typing import Dict, Optional, Tuple

from input_schema import parse_timestamp

_KV = re.compile(r'([A-Za-z_][\w.-]*)=("(?:[^"\\]|\\.)*"|\S+)')
_TS = re.compile(r"^(\d{4}-\d\d-\d\dT[\d:]+Z)\s+(.*)$")
_BRACKET = re.compile(r"^\[(\w+)\]\s+\[([^\]]+)\]\s+\[([^\]]+)\]\s+([\w.]+):\s*(.*)$")
_SYSLOG = re.compile(r"^<\d+>\d+\s+\S+\s+(\S+)\s+(\S+)\s+-\s+-\s+(.*)$")
_NULLS = {"null", "None", ""}


def _unquote(value: str) -> Optional[str]:
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        value = value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return None if value in _NULLS else value


def parse_kv(text: str) -> Dict[str, Optional[str]]:
    return {k: _unquote(v) for k, v in _KV.findall(text)}


def _norm(fields: Dict[str, Optional[str]]) -> Dict[str, Optional[str]]:
    for alias, canonical in (("severity", "level"), ("requestId", "trace_id"), ("function", "service"),
                             ("logger", "service")):
        if alias in fields and canonical not in fields:
            fields[canonical] = fields.pop(alias)
    return fields


def parse_line(line: str) -> Optional[Tuple[datetime, Dict[str, Optional[str]]]]:
    match = _TS.match(line.strip())
    if not match:
        return None
    when, rest = parse_timestamp(match.group(1)), match.group(2)
    fields: Dict[str, Optional[str]]
    if rest.startswith("{"):
        try:
            raw = json.loads(rest)
        except json.JSONDecodeError:
            return None
        fields = {k: (None if v in (None, "null") else str(v)) for k, v in raw.items()}
    elif rest.startswith("["):
        m = _BRACKET.match(rest)
        if not m:
            return None
        fields = {"level": m.group(1), "service": m.group(2), "trace_id": m.group(3), "event": m.group(4)}
        fields.update(parse_kv(m.group(5)))
    elif rest.startswith("|"):
        parts = [p.strip() for p in rest[1:].split("|", 4)]
        if len(parts) < 4:
            return None
        fields = {"level": parts[0], "service": parts[1], "trace_id": parts[2], "event": parts[3]}
        if len(parts) > 4:
            fields.update(parse_kv(parts[4]))
    elif rest.startswith("<"):
        m = _SYSLOG.match(rest)
        if not m:
            return None
        fields = {"service": m.group(1), "trace_id": m.group(2)}
        fields.update(parse_kv(m.group(3)))
    else:
        fields = parse_kv(rest)
        inner = fields.pop("message", None)
        if inner:
            fields.update(parse_kv(inner))
    return when, _norm(fields)
