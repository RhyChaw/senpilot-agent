"""Parse an inbound email into a structured request (matter number + document type).

Primary path uses Claude to read natural language robustly ("Can you grab the other
docs for M12205?"). A deterministic regex parser is the fallback when no API key is
configured or the API call fails, so the agent still works offline.
"""
from __future__ import annotations

import json
import os
import re
from typing import Optional

from .models import DOC_TYPES, AgentRequest

_MATTER_RE = re.compile(r"\bM\s*0*?(\d{4,6})\b", re.IGNORECASE)

# Phrases people might use, mapped to the canonical tab label.
_TYPE_ALIASES = {
    "exhibit": "Exhibits",
    "exhibits": "Exhibits",
    "key document": "Key Documents",
    "key documents": "Key Documents",
    "key doc": "Key Documents",
    "key docs": "Key Documents",
    "other document": "Other Documents",
    "other documents": "Other Documents",
    "other doc": "Other Documents",
    "other docs": "Other Documents",
    "transcript": "Transcripts",
    "transcripts": "Transcripts",
    "recording": "Recordings",
    "recordings": "Recordings",
}

_SYSTEM = (
    "You extract structured requests from emails sent to a regulatory-filings agent. "
    "The user names a matter number (format: the letter M followed by 5 digits, e.g. "
    "M12205) and one document type. Valid document types are exactly: Exhibits, "
    "Key Documents, Other Documents, Transcripts, Recordings. Respond with ONLY a JSON "
    'object: {"matter_number": "M12205", "doc_type": "Other Documents"}. If the matter '
    "number or document type is missing or ambiguous, set that field to null. Do not "
    "guess a document type that the user did not mention."
)


def _normalize_matter(raw: str) -> Optional[str]:
    m = _MATTER_RE.search(raw or "")
    if not m:
        return None
    return "M" + m.group(1).zfill(5)


def regex_parse(text: str) -> Optional[AgentRequest]:
    """Deterministic fallback parser."""
    matter = _normalize_matter(text)
    doc_type = None
    low = (text or "").lower()
    # Prefer the longest alias match (so "other documents" beats "documents").
    for alias in sorted(_TYPE_ALIASES, key=len, reverse=True):
        if alias in low:
            doc_type = _TYPE_ALIASES[alias]
            break
    if matter and doc_type:
        return AgentRequest(matter_number=matter, doc_type=doc_type)
    return None


def claude_parse(text: str) -> Optional[AgentRequest]:
    """Use Claude to parse; returns None if it can't extract a valid request."""
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        return None
    try:
        from anthropic import Anthropic

        client = Anthropic(api_key=api_key)
        model = os.environ.get("CLAUDE_MODEL", "claude-opus-4-8")
        msg = client.messages.create(
            model=model,
            max_tokens=200,
            system=_SYSTEM,
            messages=[{"role": "user", "content": text or ""}],
        )
        raw = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        raw = raw.strip().strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:].strip()
        data = json.loads(raw)
        matter = _normalize_matter(str(data.get("matter_number") or ""))
        doc_type = data.get("doc_type")
        if matter and doc_type in DOC_TYPES:
            return AgentRequest(matter_number=matter, doc_type=doc_type)
        return None
    except Exception:
        return None


def parse_request(subject: str, body: str) -> Optional[AgentRequest]:
    """Parse an email into an AgentRequest, or None if it isn't a valid request."""
    text = f"Subject: {subject or ''}\n\n{body or ''}".strip()
    return claude_parse(text) or regex_parse(text)


if __name__ == "__main__":
    import sys

    sample = " ".join(sys.argv[1:]) or "Hi Agent, can you give me Other Documents from M12205? Thanks!"
    print(parse_request("", sample))
