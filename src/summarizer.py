"""Compose the natural-language summary for the reply email.

Claude drafts a friendly summary from the scraped facts; a deterministic template is
used as a fallback so the agent always produces a sensible message.
"""
from __future__ import annotations

import os

from .models import DOC_TYPES, ScrapeResult


def _counts_phrase(res: ScrapeResult) -> str:
    """e.g. '13 Exhibits, 5 Key Documents, 42 Other Documents, and no Transcripts or Recordings'."""
    counts = res.metadata.counts
    have, zero = [], []
    for t in DOC_TYPES:
        n = counts.get(t, 0)
        (have if n else zero).append((t, n))
    parts = [f"{n} {t}" for t, n in have]
    if zero:
        names = [t for t, _ in zero]
        if len(names) == 1:
            parts.append(f"no {names[0]}")
        else:
            parts.append("no " + ", ".join(names[:-1]) + f" or {names[-1]}")
    if not parts:
        return "no documents"
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + ", and " + parts[-1]


def _facts(res: ScrapeResult) -> dict:
    md = res.metadata
    return {
        "matter_number": md.matter_number,
        "title": md.title,
        "type": md.type,
        "category": md.category,
        "status": md.status,
        "date_received": md.date_received,
        "date_final": md.date_final,
        "outcome": md.outcome,
        "total_files": md.total_files,
        "counts": md.counts,
        "requested_type": res.requested_type,
        "available_in_tab": res.available_in_tab,
        "downloaded": res.downloaded_count,
    }


def template_summary(res: ScrapeResult) -> str:
    """Deterministic summary in the style of the challenge example."""
    md = res.metadata
    lines = [f"Hi there,", ""]
    head = f"{md.matter_number}"
    if md.title:
        head += f" is about the {md.title}."
    else:
        head += "."
    lines.append(head)

    if md.type or md.category:
        cat = md.category or ""
        typ = md.type or ""
        if cat and typ:
            lines.append(f"It relates to {cat} within the {typ} category.")
        elif typ:
            lines.append(f"It falls within the {typ} category.")
        elif cat:
            lines.append(f"It relates to {cat}.")

    if md.date_received or md.date_final:
        bits = []
        if md.date_received:
            bits.append(f"an initial filing on {md.date_received}")
        if md.date_final:
            bits.append(f"a final filing/decision date of {md.date_final}")
        lines.append("The matter has " + " and ".join(bits) + ".")

    lines.append(
        f"Across the matter I found {_counts_phrase(res)} "
        f"(total of {md.total_files} files)."
    )

    if res.error:
        lines.append("")
        lines.append(f"Note: {res.error}")
    elif res.available_in_tab == 0:
        lines.append(
            f"There are no {res.requested_type} on file, so there is nothing to attach."
        )
    else:
        lines.append(
            f"I downloaded {res.downloaded_count} out of the {res.available_in_tab} "
            f"{res.requested_type} and am attaching them as a ZIP here."
        )

    lines += ["", "Best,", "Your Regulatory Agent"]
    return "\n".join(lines)


def claude_summary(res: ScrapeResult) -> str | None:
    """Ask Claude to write the summary; None if unavailable."""
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        return None
    try:
        import json

        from anthropic import Anthropic

        client = Anthropic(api_key=api_key)
        model = os.environ.get("CLAUDE_MODEL", "claude-opus-4-8")
        system = (
            "You are a helpful regulatory-filings assistant writing a short email reply. "
            "Using ONLY the JSON facts provided, write a concise, friendly summary (no "
            "subject line). Mention what the matter is about, its type/category, initial "
            "and final filing dates, the per-type document counts (call out types with "
            "zero as 'no X'), and how many of the requested type you downloaded out of "
            "the total available. If 'error' is set, explain it politely and do not claim "
            "to attach files. If the requested type has zero documents, say there is "
            "nothing to attach. Do not invent facts. Sign off as 'Your Regulatory Agent'."
        )
        msg = client.messages.create(
            model=model,
            max_tokens=500,
            system=system,
            messages=[{"role": "user", "content": json.dumps(_facts(res), indent=2)}],
        )
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        return text.strip() or None
    except Exception:
        return None


def make_summary(res: ScrapeResult) -> str:
    return claude_summary(res) or template_summary(res)
