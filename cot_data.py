from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import smtplib
import tempfile
import zipfile
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urljoin

import pandas as pd
import requests
import yfinance as yf

DATA_DIR = Path(os.getenv("COT_DATA_DIR", "/data"))
ARCHIVE_DIR = DATA_DIR / "cftc_archives"
MANIFEST_FILE = DATA_DIR / "archive_manifest.json"
ALERT_CONFIG_FILE = DATA_DIR / "alert_config.json"

HISTORICAL_INDEX_URL = (
    "https://www.cftc.gov/MarketReports/"
    "CommitmentsofTraders/HistoricalCompressed/index.htm"
)
CFTC_JSON_URL = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"

CORE_CODES = [
    "043602", "067411", "067651", "084691", "088691", "090741",
    "092741", "095741", "096742", "097741", "098662", "099741",
    "112741", "134741", "232741", "299741",
]
TARGET_CODES = list(CORE_CODES)

# Default Yahoo Finance spot/front-contract tickers mapped to CFTC codes.
# Can be extended/overridden via YFINANCE_TICKER_MAP_JSON env var.
DEFAULT_SPOT_TICKERS: dict[str, str] = {
    "043602": "NG=F",
    "067411": "RB=F",
    "067651": "CL=F",
    "084691": "SI=F",
    "088691": "GC=F",
    "090741": "PA=F",
    "092741": "PL=F",
    "095741": "6A=F",
    "096742": "6B=F",
    "097741": "6C=F",
    "098662": "DX-Y.NYB",
    "099741": "6J=F",
    "112741": "6S=F",
    "134741": "6M=F",
    "232741": "6E=F",
    "299741": "BTC-USD",
}

HEADERS = {
    "User-Agent": "CoT-Watcher/1.1",
    "Accept": "application/zip,application/octet-stream,application/json,*/*",
}

MARKET_CODE = "CFTC_Contract_Market_Code"
REPORT_DATE = "Report_Date_as_MM_DD_YYYY"
MARKET_NAME = "Market_and_Exchange_Names"

ARCHIVE_LINK_PATTERN = re.compile(
    r"href\s*=\s*[\"']([^\"']*?(?:dea[_-]?fut[_-]?xls|"
    r"deafut)[^\"']*?\.zip(?:\?[^\"']*)?)[\"']",
    re.I,
)
YEAR_PATTERN = re.compile(r"(20\d{2})", re.I)


def get_spot_ticker_map() -> dict[str, str]:
    mapping = dict(DEFAULT_SPOT_TICKERS)
    raw_override = os.getenv("YFINANCE_TICKER_MAP_JSON", "").strip()
    if raw_override:
        try:
            parsed = json.loads(raw_override)
            if isinstance(parsed, dict):
                for k, v in parsed.items():
                    code = str(k).strip().zfill(6)
                    if v:
                        mapping[code] = str(v).strip()
        except json.JSONDecodeError:
            pass
    return mapping


def clean_market_code(series: pd.Series) -> pd.Series:
    return (
        series.astype("string")
        .str.strip()
        .str.replace(r"\.0$", "", regex=True)
        .str.zfill(6)
    )


def load_manifest() -> dict:
    try:
        return json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_manifest(manifest: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    MANIFEST_FILE.write_text(
        json.dumps(manifest, indent=2),
        encoding="utf-8",
    )


def load_alert_config() -> dict:
    defaults = {
        "enabled": False,
        "smtp_host": os.getenv("SMTP_HOST", ""),
        "smtp_port": int(os.getenv("SMTP_PORT", "587") or "587"),
        "smtp_user": os.getenv("SMTP_USER", ""),
        "smtp_password": os.getenv("SMTP_PASSWORD", ""),
        "email_from": os.getenv("ALERT_EMAIL_FROM", os.getenv("SMTP_USER", "")),
        "email_to": os.getenv("ALERT_EMAIL_TO", ""),
        "use_tls": os.getenv("SMTP_USE_TLS", "true").lower() in {"1", "true", "yes"},
        "min_signal_strength": 70.0,
        "only_fresh_reversals": False,
    }
    try:
        saved = json.loads(ALERT_CONFIG_FILE.read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            defaults.update({k: v for k, v in saved.items() if v is not None})
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return defaults


def save_alert_config(config: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ALERT_CONFIG_FILE.write_text(
        json.dumps(config, indent=2),
        encoding="utf-8",
    )


def send_email_alert(subject: str, body: str, config: dict | None = None) -> tuple[bool, str]:
    cfg = config or load_alert_config()
    host = (cfg.get("smtp_host") or "").strip()
    port = int(cfg.get("smtp_port") or 587)
    user = (cfg.get("smtp_user") or "").strip()
    password = cfg.get("smtp_password") or ""
    sender = (cfg.get("email_from") or user).strip()
    recipients_raw = (cfg.get("email_to") or "").strip()
    recipients = [r.strip() for r in recipients_raw.split(",") if r.strip()]

    if not host or not sender or not recipients:
        return False, "Missing SMTP host, sender address, or recipient email."

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg.set_content(body)

    try:
        with smtplib.SMTP(host, port, timeout=20) as server:
            if cfg.get("use_tls", True):
                server.starttls()
            if user:
                server.login(user, password)
            server.send_message(msg)
        return True, f"Sent email alert to {', '.join(recipients)}."
    except Exception as exc:
        return False, f"Failed to send email alert: {exc}"


def discover_annual_archives(
    session: requests.Session | None = None,
    years: int = 10,
) -> dict[int, str]:
    """Find up to `years` (default 10) of annual CFTC legacy-futures archives."""
    client = session or requests.Session()
    found: dict[int, str] = {}

    try:
        response = client.get(HISTORICAL_INDEX_URL, headers=HEADERS, timeout=30)
        response.raise_for_status()
        for match in ARCHIVE_LINK_PATTERN.finditer(response.text):
            relative_url = match.group(1).split("?")[0]
            year_match = YEAR_PATTERN.search(relative_url)
            if year_match:
                year = int(year_match.group(1))
                found[year] = urljoin(HISTORICAL_INDEX_URL, relative_url)
    except requests.RequestException:
        pass

    current_year = datetime.now().year
    min_year = current_year - max(1, years) + 1

    for year in range(min_year, current_year + 1):
        found.setdefault(
            year,
            f"https://www.cftc.gov/files/dea/history/dea_fut_xls_{year}.zip",
        )

    return {
        year: url
        for year, url in sorted(found.items())
        if min_year <= year <= current_year
    }


def download_changed_archives(years: int = 10) -> list[int]:
    """Download new or updated annual CFTC archives into persistent storage."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)

    manifest = load_manifest()
    updated_years: list[int] = []
    session = requests.Session()

    for year, url in discover_annual_archives(session, years=years).items():
        try:
            response = session.get(url, headers=HEADERS, timeout=180)
            if response.status_code == 404:
                continue
            response.raise_for_status()
        except requests.RequestException as exc:
            print(f"CFTC archive download failed for {year}: {exc}")
            continue

        digest = hashlib.sha256(response.content).hexdigest()
        previous = manifest.get(str(year), {})
        dest = ARCHIVE_DIR / f"annual_{year}.xls"

        if previous.get("sha256") == digest and dest.exists():
            continue

        try:
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                xls_members = [
                    name
                    for name in archive.namelist()
                    if Path(name).name.lower().endswith(".xls")
                ]
                if not xls_members:
                    raise ValueError(f"No .xls workbook found for {year}")
                annual_member = next(
                    (
                        name
                        for name in xls_members
                        if Path(name).name.lower() == "annual.xls"
                    ),
                    xls_members[0],
                )
                workbook_content = archive.read(annual_member)
        except (zipfile.BadZipFile, KeyError, ValueError) as exc:
            print(f"Invalid CFTC archive for {year}: {exc}")
            continue

        with tempfile.NamedTemporaryFile(
            dir=ARCHIVE_DIR,
            suffix=".xls",
            delete=False,
        ) as temporary:
            temporary.write(workbook_content)
            temporary_path = Path(temporary.name)

        shutil.move(temporary_path, dest)
        manifest[str(year)] = {
            "url": url,
            "sha256": digest,
            "downloaded_at": datetime.now().isoformat(timespec="seconds"),
        }
        updated_years.append(year)

    save_manifest(manifest)
    return updated_years


def fetch_live_cftc_json(years: int = 10) -> pd.DataFrame:
    """Fallback/supplemental fetch from CFTC Socrata JSON endpoint."""
    start_date = (
        datetime.now().date() - timedelta(days=365 * max(1, years) + 14)
    ).isoformat()
    api_token = os.getenv("CFTC_APP_TOKEN", "").strip()
    headers = dict(HEADERS)
    if api_token:
        headers["X-App-Token"] = api_token

    records_all: list[dict] = []
    offset = 0
    page_size = 20000

    while True:
        params = {
            "$limit": page_size,
            "$offset": offset,
            "$order": "report_date_as_yyyy_mm_dd ASC",
            "$where": f"report_date_as_yyyy_mm_dd >= '{start_date}T00:00:00'",
        }
        resp = requests.get(CFTC_JSON_URL, params=params, headers=headers, timeout=45)
        resp.raise_for_status()
        batch = resp.json()
        if not batch:
            break
        records_all.extend(batch)
        if len(batch) < page_size or offset >= 300000:
            break
        offset += page_size

    if not records_all:
        return pd.DataFrame()

    df = pd.DataFrame.from_records(records_all)
    df.columns = [str(c).strip() for c in df.columns]
    rename_map = {
        "cftc_contract_market_code": MARKET_CODE,
        "report_date_as_yyyy_mm_dd": REPORT_DATE,
        "market_and_exchange_names": MARKET_NAME,
        "open_interest_all": "Open_Interest_All",
        "noncomm_positions_long_all": "NonComm_Positions_Long_All",
        "noncomm_positions_short_all": "NonComm_Positions_Short_All",
        "comm_positions_long_all": "Comm_Positions_Long_All",
        "comm_positions_short_all": "Comm_Positions_Short_All",
        "contract_market_name": "Contract_Market_Name",
        "commodity": "Commodity",
        "commodity_subgroup_name": "Commodity_Subgroup_Name",
        "commodity_group_name": "Commodity_Group_Name",
    }
    df = df.rename(columns=rename_map)
    if MARKET_CODE not in df.columns or REPORT_DATE not in df.columns:
        return pd.DataFrame()

    df[MARKET_CODE] = clean_market_code(df[MARKET_CODE])
    df[REPORT_DATE] = pd.to_datetime(df[REPORT_DATE], errors="coerce")
    return df.dropna(subset=[MARKET_CODE, REPORT_DATE])


def load_history(full_columns: bool = False, years: int = 10) -> pd.DataFrame:
    """Load up to `years` of CFTC history from persistent storage, with API fallback."""
    frames: list[pd.DataFrame] = []
    cutoff_date = pd.Timestamp.now() - pd.DateOffset(years=max(1, years))

    for workbook in sorted(ARCHIVE_DIR.glob("annual_*.xls")):
        try:
            frame = pd.read_excel(
                workbook,
                engine="xlrd",
                usecols=None if full_columns else [
                    MARKET_CODE,
                    MARKET_NAME,
                    REPORT_DATE,
                    "Open_Interest_All",
                    "NonComm_Positions_Long_All",
                    "NonComm_Positions_Short_All",
                    "Comm_Positions_Long_All",
                    "Comm_Positions_Short_All",
                ],
            )
            frame.columns = [str(column).strip() for column in frame.columns]
            if MARKET_CODE not in frame.columns or REPORT_DATE not in frame.columns:
                continue

            frame[MARKET_CODE] = clean_market_code(frame[MARKET_CODE])
            frame[REPORT_DATE] = pd.to_datetime(frame[REPORT_DATE], errors="coerce")
            frame = frame.dropna(subset=[MARKET_CODE, REPORT_DATE])
            frame = frame[frame[REPORT_DATE] >= cutoff_date]
            frames.append(frame)
        except Exception as exc:
            print(f"Unable to read {workbook.name}: {exc}")

    if not frames:
        live_df = fetch_live_cftc_json(years=years)
        if live_df.empty:
            return pd.DataFrame()
        frames.append(live_df[live_df[REPORT_DATE] >= cutoff_date])

    history = pd.concat(frames, ignore_index=True, sort=False)
    history = history.drop_duplicates([MARKET_CODE, REPORT_DATE], keep="last")
    return history.sort_values(
        [MARKET_CODE, REPORT_DATE],
        ascending=[True, False],
    ).reset_index(drop=True)


def attach_tuesday_spot_prices(
    df: pd.DataFrame,
    codes: list[str] | None = None,
    ticker_map: dict[str, str] | None = None,
) -> pd.DataFrame:
    """Attach Tuesday spot/reference prices from Yahoo Finance for mapped markets."""
    out = df.copy()
    out["Spot_Ticker"] = ""
    out["Tuesday_Spot_Date"] = pd.NaT
    out["Tuesday_Spot_Price"] = pd.NA

    if out.empty or "report_date_as_yyyy_mm_dd" not in out.columns:
        return out

    mapping = ticker_map or get_spot_ticker_map()
    target_set = set(clean_market_code(pd.Series(codes or list(mapping.keys()))).tolist())
    code_col = "cftc_contract_market_code"
    date_col = "report_date_as_yyyy_mm_dd"

    out[code_col] = clean_market_code(out[code_col])
    out[date_col] = pd.to_datetime(out[date_col], errors="coerce")

    relevant_codes = [c for c in target_set if c in mapping and c in set(out[code_col])]
    if not relevant_codes:
        return out

    for code in relevant_codes:
        ticker = mapping[code]
        mask = out[code_col] == code
        dates = out.loc[mask, date_col].dropna()
        if dates.empty:
            continue

        # Target Tuesday (or exact report date if Tuesday, else nearest Tuesday <= report_date)
        start_dt = (dates.min() - pd.Timedelta(days=10)).strftime("%Y-%m-%d")
        end_dt = (dates.max() + pd.Timedelta(days=3)).strftime("%Y-%m-%d")

        try:
            hist = yf.Ticker(ticker).history(start=start_dt, end=end_dt, auto_adjust=False)
        except Exception as exc:
            print(f"Yahoo Finance lookup failed for {code} ({ticker}): {exc}")
            continue

        if hist is None or hist.empty or "Close" not in hist.columns:
            continue

        closes = hist["Close"].dropna()
        if closes.empty:
            continue

        closes_df = pd.DataFrame({
            "price_date": pd.to_datetime(closes.index).tz_localize(None).normalize(),
            "close_price": pd.to_numeric(closes.values, errors="coerce"),
        }).dropna().sort_values("price_date")

        if closes_df.empty:
            continue

        for idx in out.index[mask]:
            rep_dt = out.at[idx, date_col]
            if pd.isna(rep_dt):
                continue
            # Tuesday on or immediately preceding the report date
            days_since_tue = (rep_dt.weekday() - 1) % 7
            target_tue = (rep_dt - pd.Timedelta(days=days_since_tue)).normalize()

            eligible = closes_df[closes_df["price_date"] <= target_tue + pd.Timedelta(days=1)]
            if eligible.empty:
                eligible = closes_df[closes_df["price_date"] <= rep_dt.normalize() + pd.Timedelta(days=1)]
            if not eligible.empty:
                best = eligible.iloc[-1]
                out.at[idx, "Spot_Ticker"] = ticker
                out.at[idx, "Tuesday_Spot_Date"] = best["price_date"]
                out.at[idx, "Tuesday_Spot_Price"] = float(best["close_price"])

    return out


def make_excel(
    history_df: pd.DataFrame,
    codes: list[str] | None = None,
    start: date | None = None,
    end: date | None = None,
    latest_week_only: bool = True,
) -> bytes:
    """Export CoT + Tuesday spot data grouped by CFTC code, newest date first."""
    if history_df is None or history_df.empty:
        raise ValueError("No CoT data available to export.")

    df = history_df.copy()
    df["cftc_contract_market_code"] = clean_market_code(df["cftc_contract_market_code"])
    df["report_date_as_yyyy_mm_dd"] = pd.to_datetime(
        df["report_date_as_yyyy_mm_dd"], errors="coerce"
    )
    df = df.dropna(subset=["cftc_contract_market_code", "report_date_as_yyyy_mm_dd"])

    if codes:
        selected_codes = clean_market_code(pd.Series(codes)).tolist()
        df = df[df["cftc_contract_market_code"].isin(selected_codes)]

    if latest_week_only or start is None or end is None:
        latest_dt = df["report_date_as_yyyy_mm_dd"].max()
        df = df[df["report_date_as_yyyy_mm_dd"] == latest_dt]
    else:
        ten_yr_floor = (pd.Timestamp.now() - pd.DateOffset(years=10)).date()
        eff_start = max(start, ten_yr_floor)
        eff_end = max(end, eff_start)
        df = df[
            df["report_date_as_yyyy_mm_dd"].dt.date.between(eff_start, eff_end)
        ]

    if df.empty:
        raise ValueError("No records match the selected market codes and date filter.")

    # Grouped by CFTC code, newest report date first
    df = df.sort_values(
        ["cftc_contract_market_code", "report_date_as_yyyy_mm_dd"],
        ascending=[True, False],
    ).reset_index(drop=True)

    df["Report_Date"] = df["report_date_as_yyyy_mm_dd"].dt.strftime("%Y-%m-%d")
    if "Tuesday_Spot_Date" in df.columns:
        df["Tuesday_Spot_Date_Str"] = pd.to_datetime(
            df["Tuesday_Spot_Date"], errors="coerce"
        ).dt.strftime("%Y-%m-%d").fillna("")
    else:
        df["Tuesday_Spot_Date_Str"] = ""

    preferred_cols = [
        "cftc_contract_market_code",
        "market_and_exchange_names",
        "Report_Date",
        "Spot_Ticker",
        "Tuesday_Spot_Date_Str",
        "Tuesday_Spot_Price",
        "open_interest_all",
        "noncomm_positions_long_all",
        "noncomm_positions_short_all",
        "Net_NonComm",
        "comm_positions_long_all",
        "comm_positions_short_all",
        "Net_Comm",
        "Net_NonComm_Change",
        "Net_NonComm_3W_Momentum",
        "Net_NonComm_13W_Change",
        "Net_NonComm_26W_Change",
        "COT_Index_Pct",
        "Positioning_State",
    ]
    export_cols = [c for c in preferred_cols if c in df.columns] + [
        c for c in df.columns if c not in preferred_cols and c != "report_date_as_yyyy_mm_dd"
    ]

    from openpyxl.styles import Font

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        # Write a combined sheet sorted by CFTC code then newest date first
        df[export_cols].to_excel(writer, sheet_name="All_Markets", index=False)
        ws_all = writer.sheets["All_Markets"]
        ws_all.freeze_panes = "A2"
        ws_all.auto_filter.ref = ws_all.dimensions
        for cell in ws_all[1]:
            cell.font = Font(bold=True)

        # Also write per-CFTC-code sheets (up to Excel's 31-char sheet name limit)
        for code, grp in df.groupby("cftc_contract_market_code", sort=True):
            sheet_name = f"COT_{str(code)[-10:]}"[:31]
            grp_sorted = grp.sort_values("report_date_as_yyyy_mm_dd", ascending=False)
            grp_sorted[export_cols].to_excel(writer, sheet_name=sheet_name, index=False)
            ws = writer.sheets[sheet_name]
            ws.freeze_panes = "A2"
            for cell in ws[1]:
                cell.font = Font(bold=True)

    return output.getvalue()
