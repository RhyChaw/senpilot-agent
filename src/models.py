"""Shared data structures for the Senpilot regulatory-filing agent."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

# The five document-type tabs the user can request, as worded in the challenge.
DOC_TYPES = [
    "Exhibits",
    "Key Documents",
    "Other Documents",
    "Transcripts",
    "Recordings",
]


@dataclass
class AgentRequest:
    """A parsed inbound request: which matter + which document tab."""

    matter_number: str  # e.g. "M12205"
    doc_type: str  # one of DOC_TYPES


@dataclass
class MatterMetadata:
    """Header metadata scraped from a matter's detail page, plus per-tab counts."""

    matter_number: str
    title: str = ""  # "Halifax Regional Water Commission - ... - $69,270,000"
    status: str = ""
    type: str = ""  # e.g. "Water"
    category: str = ""  # e.g. "Capital Expenditure"
    date_received: str = ""  # initial filing
    date_final: str = ""  # final filing / final submissions
    outcome: str = ""
    # tab name -> document count, e.g. {"Exhibits": 13, "Other Documents": 21, ...}
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def total_files(self) -> int:
        return sum(self.counts.values())


@dataclass
class ScrapeResult:
    """Everything the scraper produces for one request."""

    metadata: MatterMetadata
    requested_type: str
    downloaded_files: list[str] = field(default_factory=list)  # local paths
    available_in_tab: int = 0  # total docs in the requested tab
    error: Optional[str] = None  # set if the matter wasn't found, etc.

    @property
    def downloaded_count(self) -> int:
        return len(self.downloaded_files)
