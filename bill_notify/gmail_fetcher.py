"""Gmail email fetcher module"""

import base64
import json
import logging
from collections.abc import Iterator
from datetime import datetime, timedelta
from email.header import decode_header, make_header
from email.utils import parseaddr
from pathlib import Path
from typing import List
from googleapiclient.errors import HttpError
from bill_notify.models import BillEmail, ProcessedRecord
from bill_notify.interfaces import GmailServiceProvider
from bill_notify.exceptions import GmailError


logger = logging.getLogger(__name__)


class GmailFetcher:
    """Gmail email fetcher - fetches emails with PDF attachments"""

    def __init__(
        self,
        gmail_service: GmailServiceProvider,
        download_dir: Path,
        processed_log: Path,
        label: str = "bills",
        days_back: int = 7,
        ignore_processed: bool = False,
    ):
        self._gmail = gmail_service
        self.download_dir = Path(download_dir)
        self.processed_log = Path(processed_log)
        self.label = label
        self.days_back = days_back
        self.ignore_processed = ignore_processed
        self._load_processed_emails()

    @property
    def service(self):
        """Get the Gmail service"""
        return self._gmail.gmail_service()

    def _load_processed_emails(self):
        """Load processed email IDs from log file"""
        self.processed_emails: set[str] = set()
        self.processed_records: dict[str, ProcessedRecord] = {}
        if self.processed_log.exists():
            with open(self.processed_log, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue

                    if line.startswith("{"):
                        try:
                            data = json.loads(line)
                        except json.JSONDecodeError:
                            logger.warning("Skipping invalid processed log JSON line")
                            continue

                        key = data.get("key")
                        if not key:
                            continue

                        record = ProcessedRecord(
                            key=key,
                            status=data.get("status", "success"),
                            processed_at=data.get("processed_at", ""),
                            msg_id=data.get("msg_id", ""),
                            sender=data.get("sender", ""),
                            subject=data.get("subject", ""),
                            pdf_path=data.get("pdf_path", ""),
                            event_id=data.get("event_id"),
                            error=data.get("error"),
                        )
                        self.processed_records[key] = record
                        self.processed_emails.add(key)
                    else:
                        self.processed_emails.add(line)

    def mark_processed(self, processed_key: str):
        """Mark an email or email attachment as processed"""
        self.processed_log.parent.mkdir(parents=True, exist_ok=True)
        with open(self.processed_log, "a", encoding="utf-8") as f:
            f.write(f"{processed_key}\n")
        self.processed_emails.add(processed_key)

    def mark_processed_record(self, record: ProcessedRecord):
        """Append a structured processed record."""
        self.processed_log.parent.mkdir(parents=True, exist_ok=True)
        with open(self.processed_log, "a", encoding="utf-8") as f:
            f.write(json.dumps(record.__dict__, ensure_ascii=False) + "\n")
        self.processed_emails.add(record.key)
        self.processed_records[record.key] = record

    def replace_processed(self, processed_records: list[ProcessedRecord] | list[str]):
        """Replace the processed log with the given processed records."""
        unique_records: dict[str, ProcessedRecord] = {}
        legacy_keys: list[str] = []
        for item in processed_records:
            if isinstance(item, ProcessedRecord):
                unique_records[item.key] = item
            else:
                legacy_keys.append(item)

        unique_keys = list(dict.fromkeys(legacy_keys))
        self.processed_log.parent.mkdir(parents=True, exist_ok=True)
        with open(self.processed_log, "w", encoding="utf-8") as f:
            for record in unique_records.values():
                f.write(json.dumps(record.__dict__, ensure_ascii=False) + "\n")
            for processed_key in unique_keys:
                f.write(f"{processed_key}\n")
        self.processed_records = unique_records
        self.processed_emails = set(unique_records) | set(unique_keys)

    def event_ids_for_processed_keys(self, processed_keys: list[str]) -> list[str]:
        """Return known calendar event IDs for processed keys."""
        event_ids = []
        for key in processed_keys:
            record = self.processed_records.get(key)
            if record and record.event_id:
                event_ids.append(record.event_id)
        return event_ids

    def get_label_id(self, label_name: str) -> str:
        """Get label ID"""
        try:
            results = self.service.users().labels().list(userId="me").execute()
            labels = results.get("labels", [])
            for label in labels:
                if label["name"] == label_name:
                    return label["id"]
            raise ValueError(
                f"Label '{label_name}' does not exist. Please create it in Gmail first"
            )
        except HttpError as error:
            raise GmailError(f"Failed to get label: {error}") from error

    def get_emails_with_label(self, label_name: str) -> Iterator[dict]:
        """Yield matching messages one Gmail page at a time."""
        query = f"label:{label_name}"
        if self.days_back > 0:
            since_date = (datetime.now() - timedelta(days=self.days_back)).strftime(
                "%Y/%m/%d"
            )
            query += f" after:{since_date}"

        try:
            messages = self.service.users().messages()
            request = messages.list(userId="me", q=query, maxResults=10)
            while request is not None:
                response = request.execute()
                yield from response.get("messages", [])
                request = messages.list_next(request, response)
        except HttpError as error:
            raise GmailError(f"Failed to get emails: {error}") from error

    @staticmethod
    def _pdf_parts(part: dict) -> Iterator[dict]:
        filename = part.get("filename", "")
        if filename.lower().endswith(".pdf") or part.get("mimeType") == "application/pdf":
            yield part
        for child in part.get("parts", []):
            yield from GmailFetcher._pdf_parts(child)

    def _fetch_message_pdfs(self, msg_id: str) -> Iterator[BillEmail]:
        try:
            messages = self.service.users().messages()
            message = messages.get(
                userId="me", id=msg_id, format="full", fields="payload"
            ).execute()
            payload = message.get("payload", {})
            headers = {
                header["name"].lower(): header["value"]
                for header in payload.get("headers", [])
            }
            sender = parseaddr(headers.get("from", ""))[1]
            subject = str(make_header(decode_header(headers.get("subject", "")))).strip()

            for part in self._pdf_parts(payload):
                filename = Path(part.get("filename") or "attachment.pdf").name
                path = self.download_dir / f"{msg_id}_{filename}"
                email = BillEmail(msg_id=msg_id, sender=sender, subject=subject, pdf_path=path)
                if not self.ignore_processed and email.processed_key in self.processed_emails:
                    continue

                body = part.get("body", {})
                if attachment_id := body.get("attachmentId"):
                    body = messages.attachments().get(
                        userId="me", messageId=msg_id, id=attachment_id
                    ).execute()

                encoded = body["data"]
                path.write_bytes(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
                yield email
        except HttpError as error:
            raise GmailError(f"Failed to fetch PDFs for message {msg_id}: {error}") from error

    def fetch_pending(self) -> List[BillEmail]:
        """Download pending PDFs and return their local paths and metadata."""
        self._load_processed_emails()
        self.download_dir.mkdir(parents=True, exist_ok=True)
        emails: List[BillEmail] = []
        for msg in self.get_emails_with_label(self.label):
            msg_id = msg["id"]
            if not self.ignore_processed and msg_id in self.processed_emails:
                continue
            emails.extend(self._fetch_message_pdfs(msg_id))
        return emails
