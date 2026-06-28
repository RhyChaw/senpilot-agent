"""Poll loop: the agent's main entry point.

Every POLL_INTERVAL seconds it checks the inbox for unread mail, parses each into a
matter+document-type request, scrapes + downloads from the UARB database, zips the
files, and replies with a summary. Unparseable mail gets a polite clarification reply.
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
import time
import traceback
import zipfile

from dotenv import load_dotenv

from .gmail_client import GmailClient
from .models import DOC_TYPES
from .parser import parse_request
from .scraper import fetch_matter
from .summarizer import make_summary

load_dotenv()

POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL", "20"))
HEADED = os.environ.get("HEADED", "0") == "1"
CREDS = os.environ.get("GMAIL_CREDENTIALS", "credentials.json")
TOKEN = os.environ.get("GMAIL_TOKEN", "token.json")
DOWNLOAD_ROOT = os.environ.get("DOWNLOAD_ROOT", "downloads")

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")

# Gmail caps a message (with attachment + encoding overhead) at 25 MB. Stay under it.
MAX_ATTACH_BYTES = 24 * 1024 * 1024


def _sender_address(raw_from: str) -> str:
    m = _EMAIL_RE.search(raw_from or "")
    return m.group(0) if m else raw_from


def _zip(files: list[str], zip_path: str) -> str:
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            zf.write(f, arcname=os.path.basename(f))
    return zip_path


def _build_zip(files: list[str], zip_path: str, limit: int = MAX_ATTACH_BYTES):
    """Zip files up to `limit` bytes. Returns (path|None, n_attached).

    Adds files smallest-first so an oversized matter still attaches as many as
    possible. n <= 10, so rebuilding to measure each step is cheap and reliable.
    """
    if not files:
        return None, 0
    ordered = sorted(files, key=lambda f: os.path.getsize(f))
    keep: list[str] = []
    for f in ordered:
        _zip(keep + [f], zip_path)
        if os.path.getsize(zip_path) > limit:
            break
        keep.append(f)
    if not keep:
        return None, 0
    _zip(keep, zip_path)  # ensure the file on disk matches `keep`
    return zip_path, len(keep)


def _clarification_body() -> str:
    types = ", ".join(DOC_TYPES)
    return (
        "Hi there,\n\n"
        "I couldn't find a valid matter number and document type in your message. "
        "Please include a matter number (format M followed by 5 digits, e.g. M12205) "
        f"and one document type ({types}).\n\n"
        'For example: "Can you give me Other Documents from M12205?"\n\n'
        "Best,\nYour Regulatory Agent"
    )


def process_message(gmail: GmailClient, msg_id: str) -> None:
    msg = gmail.get_message(msg_id)
    sender = _sender_address(msg["from"])
    subject = msg["subject"] or ""
    reply_subject = subject if subject.lower().startswith("re:") else f"Re: {subject}".strip()
    if reply_subject in ("Re:", "Re: "):
        reply_subject = "Re: Your document request"

    print(f"  from={sender!r} subject={subject!r}")
    request = parse_request(subject, msg["body"])

    # Couldn't understand the request -> ask for clarification.
    if not request:
        print("  -> could not parse a request; sending clarification")
        gmail.send_reply(
            to=sender,
            subject=reply_subject,
            body=_clarification_body(),
            thread_id=msg["thread_id"],
            in_reply_to=msg["message_id"],
            references=msg["references"],
        )
        gmail.mark_read(msg_id)
        return

    print(f"  -> parsed: {request.matter_number} / {request.doc_type}; scraping…")
    work_dir = tempfile.mkdtemp(prefix=f"{request.matter_number}_", dir=_ensure_root())
    try:
        result = fetch_matter(
            request.matter_number, request.doc_type, work_dir, limit=10, headed=HEADED
        )
        summary = make_summary(result)

        zip_path = None
        attached = 0
        if result.downloaded_files:
            zip_name = f"{request.matter_number}_{request.doc_type.replace(' ', '_')}.zip"
            zip_path, attached = _build_zip(
                result.downloaded_files, os.path.join(work_dir, zip_name)
            )
            if attached < result.downloaded_count:
                # Some files were too large for Gmail's 25 MB limit.
                summary += (
                    f"\n\n(Note: the full set of {result.downloaded_count} files exceeds "
                    f"Gmail's 25 MB attachment limit, so the ZIP contains the "
                    f"{attached} that fit.)"
                )

        print(
            f"  -> downloaded {result.downloaded_count}/{result.available_in_tab}, "
            f"attached {attached}; replying{' with ZIP' if zip_path else ''}"
        )
        gmail.send_reply(
            to=sender,
            subject=reply_subject,
            body=summary,
            thread_id=msg["thread_id"],
            in_reply_to=msg["message_id"],
            references=msg["references"],
            attachment_path=zip_path,
        )
        gmail.mark_read(msg_id)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def _ensure_root() -> str:
    os.makedirs(DOWNLOAD_ROOT, exist_ok=True)
    return DOWNLOAD_ROOT


def main() -> None:
    gmail = GmailClient(CREDS, TOKEN)
    print(f"Agent inbox: {gmail.address}")
    print(f"Polling every {POLL_INTERVAL}s. Ctrl-C to stop.\n")
    while True:
        try:
            unread = gmail.list_unread()
            if unread:
                print(f"[{time.strftime('%H:%M:%S')}] {len(unread)} new message(s)")
            for msg_id in unread:
                try:
                    process_message(gmail, msg_id)
                except Exception:  # noqa: BLE001 — never let one bad email kill the loop
                    print("  !! error processing message:\n" + traceback.format_exc())
                    try:
                        gmail.mark_read(msg_id)
                    except Exception:
                        pass
        except Exception:  # noqa: BLE001
            print("!! poll error:\n" + traceback.format_exc())
        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()
