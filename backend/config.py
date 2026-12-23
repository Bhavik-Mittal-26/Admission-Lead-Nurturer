from pathlib import Path

from dotenv import load_dotenv

import os


PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")


KIPPS_API_KEY = os.getenv("KIPPS_API_KEY", "").strip()
KIPPS_BASE_URL = os.getenv("KIPPS_BASE_URL", "").strip().rstrip("/")
FOLLOWUPS_DB_PATH = Path(
    os.getenv("FOLLOWUPS_DB_PATH", str(PROJECT_ROOT / "followups.sqlite3"))
).expanduser()
WHATSAPP_SEND_ENABLED = os.getenv(
    "KIPPS_WHATSAPP_SEND_ENABLED", "false"
).strip().lower() in {"1", "true", "yes", "on"}
WHATSAPP_APPROVED_TEMPLATE_NAMES = frozenset(
    template_name.strip()
    for template_name in os.getenv(
        "KIPPS_WHATSAPP_APPROVED_TEMPLATE_NAMES", ""
    ).split(",")
    if template_name.strip()
)
