"""Application-wide constants"""

# Gmail related
DEFAULT_GMAIL_LABEL = "bills"
DEFAULT_DAYS_BACK = 7

# Calendar related
DEFAULT_CALENDAR_ID = "primary"
DEFAULT_REMINDER_DAYS = 3
DEFAULT_TIMEZONE = "Asia/Taipei"

# Event creation
EVENT_SUMMARY_PREFIX = "[Bill]"
EVENT_SUMMARY_SUFFIX = "- Payment Due"
DEFAULT_SUMMARY_KEYWORDS = ["bill", "payment", "due"]
PREFIXES_TO_REMOVE = ["[Bill]", "Bill:", "Invoice:", "Payment:"]
