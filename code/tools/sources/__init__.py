"""Source-specific evidence tools. Add a source by subclassing base.Source and listing it in SOURCES."""

from typing import List, Tuple

from tools.sources import activity
from tools.sources.base import Source, make_tool
from tools.sources.databases import DatabaseSource
from tools.sources.documents import DocumentSource
from tools.sources.logs import LogSource
from tools.sources.records import RecordSource

SOURCES: Tuple[Source, ...] = (RecordSource(), DatabaseSource(), LogSource(), DocumentSource())


def gathering_tools(sources: Tuple[Source, ...] = SOURCES) -> List[tuple]:
    """(name, tool) pairs for the EVIDENCE_GATHERING stage of the toolbox, one per source."""
    return [(f"gather_{s.name}", make_tool(s)) for s in sources] + [("gather_activity", activity.make_tool())]
