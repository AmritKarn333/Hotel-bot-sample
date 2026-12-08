import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

TZ = ZoneInfo(os.getenv("TIMEZONE", "Asia/Kolkata"))

# WhatsApp Cloud API
WA_TOKEN = os.getenv("WA_TOKEN", "")            # permanent access token
WA_PHONE_ID = os.getenv("WA_PHONE_ID", "")      # phone number ID (not the phone number)
WA_API_VERSION = os.getenv("WA_API_VERSION", "v21.0")
VERIFY_TOKEN = os.getenv("VERIFY_TOKEN", "change-me")
APP_SECRET = os.getenv("APP_SECRET", "")        # optional: verifies Meta's signature
OWNER_PHONE = os.getenv("OWNER_PHONE", "")      # e.g. 919876543210, gets booking alerts

# Booking rules
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "")
TELEGRAM_WEBHOOK_URL = os.getenv("TELEGRAM_WEBHOOK_URL", "")
TELEGRAM_OWNER_CHAT_ID = os.getenv("TELEGRAM_OWNER_CHAT_ID", "")

MAX_HOURS = int(os.getenv("MAX_HOURS", "168"))
HOURLY_RATES = {"Hotel One": 200, "Hotel Two": 250, "Hotel Three": 150}
DB_PATH = os.getenv("DB_PATH", "hotel.db")

# Google Sheets (optional; bot works without it)
SHEET_ID = os.getenv("SHEET_ID", "")
GOOGLE_CREDS_FILE = os.getenv("GOOGLE_CREDS_FILE", "")
GOOGLE_CREDS_JSON = os.getenv("GOOGLE_CREDS_JSON", "")


def now() -> datetime:
    return datetime.now(TZ)


def today() -> date:
    return now().date()


def window_end(t: date | None = None) -> date:
    """Last bookable day: end of the month 11 months after the current one
    (this whole month + the next 11 months)."""
    t = t or today()
    m = t.month - 1 + 12
    y = t.year + m // 12
    m = m % 12 + 1
    return date(y, m, 1) - timedelta(days=1)

# Railway supplies the public hostname. Local installations may supply the full page URL.
_public_domain = os.getenv("RAILWAY_PUBLIC_DOMAIN")
CALENDAR_URL = os.getenv("CALENDAR_URL") or (f"https://{_public_domain}/calendar" if _public_domain else "")
