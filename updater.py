from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from cot_data import (
    DATA_DIR,
    download_changed_archives,
    load_alert_config,
    send_email_alert,
)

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


def check_for_updates(years: int = 10) -> list[int]:
    """Check CFTC archives, persist up to 10 years, and send email if configured."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    checked_at = datetime.now(EASTERN)

    try:
        updated_years = download_changed_archives(years=years)
        alert_status = "skipped"
        cfg = load_alert_config()

        if updated_years and cfg.get("enabled"):
            ok, msg = send_email_alert(
                subject=f"[CoT-Watcher] CFTC Archives Updated ({updated_years})",
                body=(
                    f"CFTC archives updated at {checked_at.isoformat()}.\n"
                    f"Updated years: {updated_years}\n"
                    f"Data directory: {DATA_DIR}"
                ),
                config=cfg,
            )
            alert_status = msg if ok else f"error: {msg}"

        status = {
            "checked_at_eastern": checked_at.isoformat(),
            "result": "completed",
            "updated_years": updated_years,
            "alert_status": alert_status,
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
    print("CFTC updater started. Schedule: Friday 19:00 America/New_York (10Y history).")

    try:
        check_for_updates(years=10)
    except Exception:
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
            check_for_updates(years=10)
        except Exception:
            pass


if __name__ == "__main__":
    main()
