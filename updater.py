from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from cot_data import (
    DATA_DIR,
    download_changed_archives,
    load_alert_config,
    load_watchlist,
    send_email_alert,
)

EASTERN = ZoneInfo("America/New_York")
STATUS_FILE = DATA_DIR / "updater_status.json"
REFRESH_STATE_FILE = DATA_DIR / "on_demand_refresh.json"
DEFAULT_COOLDOWN_SECONDS = 3600


def should_run_on_demand(cooldown_seconds: int = DEFAULT_COOLDOWN_SECONDS, force: bool = False) -> bool:
    """Return True if an on-demand refresh should run when the app page is opened."""
    if force:
        return True
    if not REFRESH_STATE_FILE.exists():
        return True
    try:
        payload = json.loads(REFRESH_STATE_FILE.read_text(encoding="utf-8"))
        last_ts = float(payload.get("last_refresh_epoch", 0.0))
        return (time.time() - last_ts) >= max(0, cooldown_seconds)
    except Exception:
        return True


def record_on_demand_refresh() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    REFRESH_STATE_FILE.write_text(
        json.dumps({"last_refresh_epoch": time.time()}, indent=2),
        encoding="utf-8",
    )


def run_on_demand_refresh(
    years: int = 10,
    cooldown_seconds: int = DEFAULT_COOLDOWN_SECONDS,
    force: bool = False,
) -> dict:
    """Refresh CFTC archives on demand (only when page is opened or forced)."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    checked_at = datetime.now(EASTERN)

    if not should_run_on_demand(cooldown_seconds=cooldown_seconds, force=force):
        existing_status = {}
        if STATUS_FILE.exists():
            try:
                existing_status = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
            except Exception:
                existing_status = {}
        return {
            "checked_at_eastern": checked_at.isoformat(),
            "result": "cached_cooldown",
            "updated_years": existing_status.get("updated_years", []),
            "alert_status": "skipped",
        }

    watchlist = load_watchlist()
    active_codes = list(watchlist.keys())

    try:
        updated_years = download_changed_archives(years=years, allowed_codes=active_codes)
        record_on_demand_refresh()
        alert_status = "skipped"
        cfg = load_alert_config()

        if updated_years and cfg.get("enabled"):
            ok, msg = send_email_alert(
                subject=f"[CoT-Watcher] CFTC Archives Updated ({updated_years})",
                body=(
                    f"CFTC archives updated on demand at {checked_at.isoformat()}.\n"
                    f"Updated years: {updated_years}\n"
                    f"Tracked codes ({len(active_codes)}): {', '.join(active_codes)}\n"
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
            f"[{checked_at.isoformat()}] On-demand CFTC refresh completed. "
            f"Updated years: {updated_years or 'none'}"
        )
        return status
    except Exception as exc:
        status = {
            "checked_at_eastern": checked_at.isoformat(),
            "result": "failed",
            "error": str(exc),
        }
        print(f"[{checked_at.isoformat()}] On-demand CFTC refresh failed: {exc}")
        raise
    finally:
        STATUS_FILE.write_text(
            json.dumps(status, indent=2),
            encoding="utf-8",
        )


def main() -> None:
    """Single one-shot execution when invoked directly (no background loop)."""
    run_on_demand_refresh(years=10, cooldown_seconds=0, force=True)


if __name__ == "__main__":
    main()
