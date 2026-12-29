"""The two prints use a fixed day/night schedule in the server time zone."""

from datetime import datetime
from typing import Any

from app.tz_resolve import app_timezone


def fetch(
    options: dict[str, Any], settings: dict[str, Any], *, ctx: dict[str, Any]
) -> dict[str, str]:
    now = datetime.now(app_timezone())
    return {"date": now.date().isoformat(), "light": "dawn" if 6 <= now.hour < 18 else "dusk"}
