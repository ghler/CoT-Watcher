from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from cot_data import DATA_DIR, download_changed_archives

EASTERN = ZoneInfo("America/New_York")
STATUS_FILE = DATA_DIR / "updater_status.json"


def next_friday_run(now: datetime | None = None) -> datetime:
    """Return the next Friday at 19:00 America/New_York."""
    current = now.astimezone(EASTERN) if now else datetime.now(EASTERN)
    days_until_friday = (4 - current.weekday()) % 7
    target = (current + timedelta(days=days_until_friday)).replace(
        hour=19,
        minute=0,
        second=0,
        microsecond=0,
    )
    if target <= current:
        target += timedelta(days=7)
    return target


def check_for_updates() -> list[int]:
    """Check CFTC archives and record when this updater last ran."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    checked_at = datetime.now(EASTERN)

    try:
        updated_years = download_changed_archives()
        status = {
            "checked_at_eastern": checked_at.isoformat(),
            "result": "completed",
            "updated_years": updated_years,
        }
        print(
            f"[{checked_at.isoformat()}] CFTC check completed. "
            f"Updated years: {updated_years or 'none'}"
        )
        return updated_years
    except Exception as exc:
        status = {
            "checked_at_eastern": checked_at.isoformat(),
            "result": "failed",
            "error": str(exc),
        }
        print(f"[{checked_at.isoformat()}] CFTC check failed: {exc}")
        raise
    finally:
        STATUS_FILE.write_text(
            json.dumps(status, indent=2),
            encoding="utf-8",
        )


def main() -> None:
    print("CFTC updater started. Schedule: Friday 19:00 America/New_York.")

    # Check once on startup so the first deployment can populate /data
    # without waiting until Friday evening.
    try:
        check_for_updates()
    except Exception:
        # Keep the scheduler alive; a later scheduled run can try again.
        pass

    while True:
        target = next_friday_run()
        now = datetime.now(EASTERN)
        seconds_until_run = max(1, (target - now).total_seconds())

        print(
            f"Next scheduled CFTC check: {target.isoformat()} "
            f"(in about {seconds_until_run / 3600:.1f} hours)"
        )

        time.sleep(seconds_until_run)

        try:
            check_for_updates()
        except Exception:
            # Keep the updater running after transient network or source errors.
            pass


if __name__ == "__main__":
    main()
