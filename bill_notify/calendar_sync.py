"""Google Calendar sync module"""

import logging
import re
import unicodedata
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
from googleapiclient.errors import HttpError
from bill_notify.interfaces import CalendarServiceProvider
from bill_notify.models import ExtractedBill, CalendarEvent
from bill_notify.constants import DEFAULT_TIMEZONE, DEFAULT_SUMMARY_KEYWORDS
from bill_notify.exceptions import CalendarError


logger = logging.getLogger(__name__)

MAX_EVENT_REMINDERS = 5


class CalendarSync:
    """Google Calendar synchronizer"""

    def __init__(
        self,
        calendar_service: CalendarServiceProvider,
        calendar_id: str = "primary",
        reminder_days: int | list[int] = 3,
        timezone: str = DEFAULT_TIMEZONE,
        overwrite_existing: bool = False,
    ):
        self._calendar = calendar_service
        self.calendar_id = calendar_id
        self.reminder_days = reminder_days
        self.timezone = timezone
        self.overwrite_existing = overwrite_existing

    @property
    def service(self):
        """Get the Calendar service"""
        return self._calendar.calendar_service()

    def create_event(self, event: CalendarEvent) -> str:
        """
        Create an event in calendar.
        Args:
            event: CalendarEvent to create
        Returns:
            Created event ID
        """
        start_date = event.due_date.isoformat()
        end_date = (event.due_date + timedelta(days=1)).isoformat()

        logger.debug("Calendar event summary: %s", event.summary)

        event_body = {
            "summary": event.summary,
            "description": event.description,
            "start": {
                "date": start_date,
                "timeZone": self.timezone,
            },
            "end": {
                "date": end_date,
                "timeZone": self.timezone,
            },
            "reminders": {
                "useDefault": False,
                "overrides": self._build_reminder_overrides(event.reminder_days),
            },
        }

        logger.debug("Calendar event body: %s", event_body)

        try:
            result = (
                self.service.events()
                .insert(calendarId=self.calendar_id, body=event_body)
                .execute()
            )
            event_id = result["id"]
            logger.info(f"Created calendar event: {event.summary} - {start_date}")
            return event_id
        except HttpError as error:
            raise CalendarError(f"Failed to create calendar event: {error}") from error

    def _build_reminder_overrides(self, reminder_days: list[int]) -> list[dict]:
        """Build Calendar reminder overrides within Google's per-event limit."""
        overrides = [
            {"method": "popup", "minutes": 24 * 60 * reminder_day}
            for reminder_day in reminder_days
        ]
        overrides.extend(
            {"method": "email", "minutes": 24 * 60 * reminder_day}
            for reminder_day in reminder_days
        )

        if len(overrides) > MAX_EVENT_REMINDERS:
            logger.warning(
                "Calendar supports at most %s reminders per event; "
                "truncating %s requested reminders",
                MAX_EVENT_REMINDERS,
                len(overrides),
            )

        return overrides[:MAX_EVENT_REMINDERS]

    def check_event_exists(self, bill: ExtractedBill) -> bool:
        """
        Check if similar event exists for this bill.
        Prevents duplicate events from same sender/file.
        """
        try:
            matching_events = self._find_matching_events(bill)
            if not matching_events:
                return False

            if self.overwrite_existing:
                for event in matching_events:
                    event_id = event.get("id")
                    if event_id:
                        self.delete_event(event_id)
                return False

            return True
        except HttpError as error:
            raise CalendarError(f"Failed to check event: {error}") from error

    def delete_event(self, event_id: str) -> None:
        """Delete an event from calendar."""
        try:
            self.service.events().delete(
                calendarId=self.calendar_id,
                eventId=event_id,
            ).execute()
            logger.info(f"Deleted calendar event: {event_id}")
        except HttpError as error:
            raise CalendarError(f"Failed to delete calendar event: {error}") from error

    def _find_matching_events(self, bill: ExtractedBill) -> list[dict]:
        """Find events matching the bill source on the bill due date."""
        due_date = bill.due_date
        timezone = ZoneInfo(self.timezone)
        time_min = datetime.combine(due_date, time.min, tzinfo=timezone).isoformat()
        time_max = datetime.combine(
            due_date + timedelta(days=1), time.min, tzinfo=timezone
        ).isoformat()

        events_result = (
            self.service.events()
            .list(
                calendarId=self.calendar_id,
                timeMin=time_min,
                timeMax=time_max,
                singleEvents=True,
                orderBy="startTime",
            )
            .execute()
        )

        events = events_result.get("items", [])
        return [event for event in events if self._event_matches_bill(event, bill)]

    def _event_matches_bill(self, event: dict, bill: ExtractedBill) -> bool:
        """Check whether an existing event matches the bill."""
        summary = event.get("summary", "").lower()
        matches_keywords = any(
            keyword.lower() in summary for keyword in DEFAULT_SUMMARY_KEYWORDS
        )

        if not matches_keywords:
            return False

        if bill.source:
            description = event.get("description", "")
            description_lower = description.lower()

            source_key = bill.source.processed_key.lower()
            if source_key and source_key in description_lower:
                return True

            pdf_name = bill.source.pdf_path.name.lower()
            if (
                bill.source.pdf_path
                and pdf_name
                and pdf_name in description_lower
            ):
                return True

            if self._matches_bill_identity(event, bill, description):
                return True

            return False

        return True

    def _matches_bill_identity(
        self, event: dict, bill: ExtractedBill, description: str
    ) -> bool:
        """Match another attachment or re-sent email for the same logical bill.

        Attachment-specific keys still take precedence. This fallback also
        requires the same sender, normalized bill summary, and normalized
        original attachment name so cards/accounts with different summaries or
        attachment identifiers remain distinct.
        """
        source = bill.source
        if not source or not source.sender:
            return False

        existing_sender = self._description_field(description, "Sender")
        if existing_sender.casefold() != source.sender.strip().casefold():
            return False

        expected_summary = bill.summary or source.subject
        current_summary = self._normalize_bill_identity(expected_summary)
        existing_summary = self._normalize_bill_identity(
            event.get("summary", "")
        )
        if not current_summary or current_summary != existing_summary:
            return False

        existing_source_key = self._description_field(description, "Source Key")
        existing_msg_id = existing_source_key.split(":", 1)[0].strip()
        existing_filename = self._description_field(description, "Source")
        current_filename = self._original_filename(source.pdf_path.name, source.msg_id)
        existing_filename = self._original_filename(
            existing_filename, existing_msg_id
        )
        current_file_identity = self._normalize_bill_identity(current_filename)
        existing_file_identity = self._normalize_bill_identity(existing_filename)

        return bool(
            current_file_identity
            and current_file_identity == existing_file_identity
        )

    @staticmethod
    def _description_field(description: str, name: str) -> str:
        """Read a labeled field from both current and legacy event descriptions."""
        labels = r"Source Key|Source|Email Subject|Sender|Extracted|Amount"
        match = re.search(
            rf"\b{re.escape(name)}:\s*(.*?)(?=\s+(?:{labels}):|$)",
            description,
            flags=re.IGNORECASE | re.DOTALL,
        )
        return " ".join(match.group(1).split()) if match else ""

    @staticmethod
    def _original_filename(filename: str, message_id: str) -> str:
        """Remove GmailFetcher’s message-ID prefix from an attachment name."""
        filename = filename.strip()
        prefix = f"{message_id}_" if message_id else ""
        if prefix and filename.casefold().startswith(prefix.casefold()):
            return filename[len(prefix) :]
        return filename

    @staticmethod
    def _normalize_bill_identity(value: str) -> str:
        """Normalize bill titles and filenames while retaining account details."""
        normalized = unicodedata.normalize("NFKC", value).casefold()

        def normalize_period(match: re.Match) -> str:
            year = int(match.group("year"))
            if len(match.group("year")) == 3:
                year += 1911
            month = int(match.group("month"))
            return f"{year:04d}{month:02d}"

        normalized = re.sub(
            r"(?<!\d)(?P<year>\d{3,4})\s*年\s*0?(?P<month>1[0-2]|[1-9])\s*月(?:份)?",
            normalize_period,
            normalized,
        )
        normalized = re.sub(
            r"(?:電子對帳單|電子帳單|帳單通知|帳單|繳款聯|繳費到期通知|繳費通知|通知|\bpayment\s*due\b|\bstatement\b|\binvoice\b|\bpayment\b|\bbill\b|\bdue\b|\bpdf\b)",
            "",
            normalized,
        )
        return re.sub(r"[\W_]+", "", normalized, flags=re.UNICODE)
