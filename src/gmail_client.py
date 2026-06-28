"""Thin Gmail API wrapper: OAuth, read unread requests, reply with a ZIP attachment.

Uses the Gmail API (not raw IMAP/SMTP) so attachments and threading are handled
cleanly. First run opens a browser consent screen and caches a token; afterwards it
refreshes silently.
"""
from __future__ import annotations

import base64
import os
from email.message import EmailMessage
from typing import Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]


class GmailClient:
    def __init__(self, credentials_path: str, token_path: str):
        self.credentials_path = credentials_path
        self.token_path = token_path
        self.service = self._authenticate()
        self.address = self._whoami()

    def _authenticate(self):
        creds: Optional[Credentials] = None
        if os.path.exists(self.token_path):
            creds = Credentials.from_authorized_user_file(self.token_path, SCOPES)
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                flow = InstalledAppFlow.from_client_secrets_file(
                    self.credentials_path, SCOPES
                )
                creds = flow.run_local_server(port=0)
            with open(self.token_path, "w") as fh:
                fh.write(creds.to_json())
        return build("gmail", "v1", credentials=creds, cache_discovery=False)

    def _whoami(self) -> str:
        return self.service.users().getProfile(userId="me").execute()["emailAddress"]

    # ----------------------------------------------------------------- reading
    def list_unread(self, max_results: int = 10) -> list[str]:
        """Return message ids of unread messages in the inbox (oldest first)."""
        resp = (
            self.service.users()
            .messages()
            .list(userId="me", q="is:unread in:inbox", maxResults=max_results)
            .execute()
        )
        ids = [m["id"] for m in resp.get("messages", [])]
        return list(reversed(ids))  # process oldest first

    def get_message(self, msg_id: str) -> dict:
        """Return a normalized dict: from, subject, body, thread_id, message_id, references."""
        msg = (
            self.service.users()
            .messages()
            .get(userId="me", id=msg_id, format="full")
            .execute()
        )
        headers = {h["name"].lower(): h["value"] for h in msg["payload"].get("headers", [])}
        return {
            "id": msg_id,
            "thread_id": msg.get("threadId"),
            "from": headers.get("from", ""),
            "subject": headers.get("subject", ""),
            "message_id": headers.get("message-id", ""),
            "references": headers.get("references", ""),
            "body": _extract_body(msg["payload"]),
        }

    def mark_read(self, msg_id: str) -> None:
        self.service.users().messages().modify(
            userId="me", id=msg_id, body={"removeLabelIds": ["UNREAD"]}
        ).execute()

    # ----------------------------------------------------------------- sending
    def send_reply(
        self,
        to: str,
        subject: str,
        body: str,
        thread_id: Optional[str] = None,
        in_reply_to: Optional[str] = None,
        references: Optional[str] = None,
        attachment_path: Optional[str] = None,
    ) -> dict:
        message = EmailMessage()
        message["To"] = to
        message["From"] = self.address
        message["Subject"] = subject
        if in_reply_to:
            message["In-Reply-To"] = in_reply_to
            message["References"] = (references + " " + in_reply_to).strip() if references else in_reply_to
        message.set_content(body)

        if attachment_path and os.path.exists(attachment_path):
            with open(attachment_path, "rb") as fh:
                data = fh.read()
            message.add_attachment(
                data,
                maintype="application",
                subtype="zip",
                filename=os.path.basename(attachment_path),
            )

        raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
        send_body = {"raw": raw}
        if thread_id:
            send_body["threadId"] = thread_id
        return (
            self.service.users()
            .messages()
            .send(userId="me", body=send_body)
            .execute()
        )


def _extract_body(payload: dict) -> str:
    """Recursively pull the text/plain (fallback text/html-stripped) body."""
    def walk(part) -> Optional[str]:
        mime = part.get("mimeType", "")
        body = part.get("body", {})
        data = body.get("data")
        if mime == "text/plain" and data:
            return base64.urlsafe_b64decode(data).decode("utf-8", "replace")
        for sub in part.get("parts", []) or []:
            got = walk(sub)
            if got:
                return got
        if mime == "text/html" and data:
            import re

            html = base64.urlsafe_b64decode(data).decode("utf-8", "replace")
            return re.sub(r"<[^>]+>", " ", html)
        return None

    return (walk(payload) or "").strip()
