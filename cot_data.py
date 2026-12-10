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
from openpyxl.styles import Font

DATA_DIR = Path(os.getenv("COT_DATA_DIR", "/data"))
ARCHIVE_DIR = DATA_DIR / "cftc_archives"
MANIFEST_FILE = DATA_DIR / "archive_manifest.json"
ALERT_CONFIG_FILE = DATA_DIR / "alert_config.json"
WATCHLIST_FILE = DATA_DIR / "watchlist.json"

HISTORICAL_INDEX_URL = (
    "https://www.cftc.gov/MarketReports/"
    "CommitmentsofTraders/HistoricalCompressed/index.htm"
)
CFTC_JSON_URL = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"

# Exact 128 headers from Header.xls (Columns A through DX)
CFTC_EXPORT_COLUMNS: list[str] = [
    "Market_and_Exchange_Names",
    "As_of_Date_In_Form_YYMMDD",
    "Report_Date_as_MM_DD_YYYY",
    "CFTC_Contract_Market_Code",
    "CFTC_Market_Code",
    "CFTC_Region_Code",
    "CFTC_Commodity_Code",
    "Open_Interest_All",
    "NonComm_Positions_Long_All",
    "NonComm_Positions_Short_All",
    "NonComm_Postions_Spread_All",
    "Comm_Positions_Long_All",
    "Comm_Positions_Short_All",
    "Tot_Rept_Positions_Long_All",
    "Tot_Rept_Positions_Short_All",
    "NonRept_Positions_Long_All",
    "NonRept_Positions_Short_All",
    "Open_Interest_Old",
    "NonComm_Positions_Long_Old",
    "NonComm_Positions_Short_Old",
    "NonComm_Postions_Spread_Old",
    "Comm_Positions_Long_Old",
    "Comm_Positions_Short_Old",
    "Tot_Rept_Positions_Long_Old",
    "Tot_Rept_Positions_Short_Old",
    "NonRept_Positions_Long_Old",
    "NonRept_Positions_Short_Old",
    "Open_Interest_Other",
    "NonComm_Positions_Long_Other",
    "NonComm_Positions_Short_Other",
    "NonComm_Postions_Spread_Other",
    "Comm_Positions_Long_Other",
    "Comm_Positions_Short_Other",
    "Tot_Rept_Positions_Long_Other",
    "Tot_Rept_Positions_Short_Other",
    "NonRept_Positions_Long_Other",
    "NonRept_Positions_Short_Other",
    "Change_in_Open_Interest_All",
    "Change_in_NonComm_Long_All",
    "Change_in_NonComm_Short_All",
    "Change_in_NonComm_Spead_All",
    "Change_in_Comm_Long_All",
    "Change_in_Comm_Short_All",
    "Change_in_Tot_Rept_Long_All",
    "Change_in_Tot_Rept_Short_All",
    "Change_in_NonRept_Long_All",
    "Change_in_NonRept_Short_All",
    "Pct_of_Open_Interest_All",
    "Pct_of_OI_NonComm_Long_All",
    "Pct_of_OI_NonComm_Short_All",
    "Pct_of_OI_NonComm_Spread_All",
    "Pct_of_OI_Comm_Long_All",
    "Pct_of_OI_Comm_Short_All",
    "Pct_of_OI_Tot_Rept_Long_All",
    "Pct_of_OI_Tot_Rept_Short_All",
    "Pct_of_OI_NonRept_Long_All",
    "Pct_of_OI_NonRept_Short_All",
    "Pct_of_Open_Interest_Old",
    "Pct_of_OI_NonComm_Long_Old",
    "Pct_of_OI_NonComm_Short_Old",
    "Pct_of_OI_NonComm_Spread_Old",
    "Pct_of_OI_Comm_Long_Old",
    "Pct_of_OI_Comm_Short_Old",
    "Pct_of_OI_Tot_Rept_Long_Old",
    "Pct_of_OI_Tot_Rept_Short_Old",
    "Pct_of_OI_NonRept_Long_Old",
    "Pct_of_OI_NonRept_Short_Old",
    "Pct_of_Open_Interest_Other",
    "Pct_of_OI_NonComm_Long_Other",
    "Pct_of_OI_NonComm_Short_Other",
    "Pct_of_OI_NonComm_Spread_Other",
    "Pct_of_OI_Comm_Long_Other",
    "Pct_of_OI_Comm_Short_Other",
    "Pct_of_OI_Tot_Rept_Long_Other",
    "Pct_of_OI_Tot_Rept_Short_Other",
    "Pct_of_OI_NonRept_Long_Other",
    "Pct_of_OI_NonRept_Short_Other",
    "Traders_Tot_All",
    "Traders_NonComm_Long_All",
    "Traders_NonComm_Short_All",
    "Traders_NonComm_Spread_All",
    "Traders_Comm_Long_All",
    "Traders_Comm_Short_All",
    "Traders_Tot_Rept_Long_All",
    "Traders_Tot_Rept_Short_All",
    "Traders_Tot_Old",
    "Traders_NonComm_Long_Old",
    "Traders_NonComm_Short_Old",
    "Traders_NonComm_Spead_Old",
    "Traders_Comm_Long_Old",
    "Traders_Comm_Short_Old",
    "Traders_Tot_Rept_Long_Old",
    "Traders_Tot_Rept_Short_Old",
    "Traders_Tot_Other",
    "Traders_NonComm_Long_Other",
    "Traders_NonComm_Short_Other",
    "Traders_NonComm_Spread_Other",
    "Traders_Comm_Long_Other",
    "Traders_Comm_Short_Other",
    "Traders_Tot_Rept_Long_Other",
    "Traders_Tot_Rept_Short_Other",
    "Conc_Gross_LE_4_TDR_Long_All",
    "Conc_Gross_LE_4_TDR_Short_All",
    "Conc_Gross_LE_8_TDR_Long_All",
    "Conc_Gross_LE_8_TDR_Short_All",
    "Conc_Net_LE_4_TDR_Long_All",
    "Conc_Net_LE_4_TDR_Short_All",
    "Conc_Net_LE_8_TDR_Long_All",
    "Conc_Net_LE_8_TDR_Short_All",
    "Conc_Gross_LE_4_TDR_Long_Old",
    "Conc_Gross_LE_4_TDR_Short_Old",
    "Conc_Gross_LE_8_TDR_Long_Old",
    "Conc_Gross_LE_8_TDR_Short_Old",
    "Conc_Net_LE_4_TDR_Long_Old",
    "Conc_Net_LE_4_TDR_Short_Old",
    "Conc_Net_LE_8_TDR_Long_Old",
    "Conc_Net_LE_8_TDR_Short_Old",
    "Conc_Gross_LE_4_TDR_Long_Other",
    "Conc_Gross_LE_4_TDR_Short_Other",
    "Conc_Gross_LE_8_TDR_Long_Other",
    "Conc_Gross_LE_8_TDR_Short_Other",
    "Conc_Net_LE_4_TDR_Long_Other",
    "Conc_Net_LE_4_TDR_Short_Other",
    "Conc_Net_LE_8_TDR_Long_Other",
    "Conc_Net_LE_8_TDR_Short_Other",
    "Contract_Units",
    "Spot Price",
    "Future Price",
]

# Default watchlist entries:
# - usd_per_unit=True inverts USD/XXX quote (e.g., USDJPY) so it represents 1 unit of XXX in USD.
# - Cross pairs (e.g., EURGBP=X) and user-added tickers use direct price with no USD conversion.
DEFAULT_WATCHLIST_CONFIG: dict[str, dict] = {
    "067651": {"label": "WTI", "spot": "CL=F", "future": "CL=F", "usd_per_unit": False},
    "084691": {"label": "Silver/USD", "spot": "XAGUSD=X", "future": "SI=F", "usd_per_unit": False},
    "088691": {"label": "Gold/USD", "spot": "XAUUSD=X", "future": "GC=F", "usd_per_unit": False},
    "090741": {"label": "CADUSD", "spot": "CADUSD=X", "future": "6C=F", "usd_per_unit": True},
    "092741": {"label": "CHFUSD", "spot": "CHFUSD=X", "future": "6S=F", "usd_per_unit": True},
    "095741": {"label": "MXNUSD", "spot": "MXNUSD=X", "future": "6M=F", "usd_per_unit": True},
    "096742": {"label": "GBPUSD", "spot": "GBPUSD=X", "future": "6B=F", "usd_per_unit": False},
    "097741": {"label": "JPYUSD", "spot": "JPYUSD=X", "future": "6J=F", "usd_per_unit": True},
    "098662": {"label": "DXY", "spot": "DX-Y.NYB", "future": "DX=F", "usd_per_unit": False},
    "099741": {"label": "EURUSD", "spot": "EURUSD=X", "future": "6E=F", "usd_per_unit": False},
    "112741": {"label": "NZDUSD", "spot": "NZDUSD=X", "future": "6N=F", "usd_per_unit": False},
    "133LM5": {"label": "BITCOINUSD", "spot": "BTC-USD", "future": "BTC=F", "usd_per_unit": False},
    "134741": {"label": "US 02Y", "spot": "^FVX", "future": "ZT=F", "usd_per_unit": False},
    "232741": {"label": "AUDUSD", "spot": "AUDUSD=X", "future": "6A=F", "usd_per_unit": False},
    "299741": {"label": "EURGBP", "spot": "EURGBP=X", "future": "EURGBP=X", "usd_per_unit": False},
}

CORE_CODES = list(DEFAULT_WATCHLIST_CONFIG.keys())
TARGET_CODES = list(CORE_CODES)

DEFAULT_SPOT_TICKERS: dict[str, str] = {
    code: meta["spot"] for code, meta in DEFAULT_WATCHLIST_CONFIG.items()
}
DEFAULT_FUTURE_TICKERS: dict[str, str] = {
    code: meta["future"] for code, meta in DEFAULT_WATCHLIST_CONFIG.items()
}

HEADERS = {
    "User-Agent": "CoT-Watcher/1.2",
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


def normalize_code(code: str) -> str:
    cleaned = str(code).strip().upper()
    if cleaned.endswith(".0"):
        cleaned = cleaned[:-2]
    if cleaned.isdigit() and len(cleaned) < 6:
        cleaned = cleaned.zfill(6)
    return cleaned


def clean_market_code(series: pd.Series) -> pd.Series:
    def _fmt(val: object) -> str:
        if val is None or pd.isna(val):
            return ""
        s = str(val).strip().upper()
        if s.endswith(".0"):
            s = s[:-2]
        if s.isdigit() and len(s) < 6:
            s = s.zfill(6)
        return s

    return series.astype("object").map(_fmt).astype("string")


def load_watchlist() -> dict[str, dict]:
    """Load persisted watchlist from /data/watchlist.json or initialize with defaults."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not WATCHLIST_FILE.exists():
        WATCHLIST_FILE.write_text(
            json.dumps(DEFAULT_WATCHLIST_CONFIG, indent=2),
            encoding="utf-8",
        )
        return {k: dict(v) for k, v in DEFAULT_WATCHLIST_CONFIG.items()}

    try:
        raw = json.loads(WATCHLIST_FILE.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not raw:
            return {k: dict(v) for k, v in DEFAULT_WATCHLIST_CONFIG.items()}
        out: dict[str, dict] = {}
        for k, v in raw.items():
            code = normalize_code(k)
            if not code or not isinstance(v, dict):
                continue
            default_meta = DEFAULT_WATCHLIST_CONFIG.get(code, {})
            spot = str(v.get("spot") or default_meta.get("spot") or "").strip()
            future = str(v.get("future") or default_meta.get("future") or spot).strip()
            label = str(v.get("label") or default_meta.get("label") or code).strip()
            usd_per_unit = bool(v.get("usd_per_unit", default_meta.get("usd_per_unit", False)))
            out[code] = {
                "label": label,
                "spot": spot,
                "future": future,
                "usd_per_unit": usd_per_unit,
            }
        return out
    except Exception:
        return {k: dict(v) for k, v in DEFAULT_WATCHLIST_CONFIG.items()}


def save_watchlist(watchlist: dict[str, dict]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    sanitized: dict[str, dict] = {}
    for k, v in watchlist.items():
        code = normalize_code(k)
        if not code:
            continue
        spot = str(v.get("spot", "")).strip()
        future = str(v.get("future", "") or spot).strip()
        label = str(v.get("label", "") or code).strip()
        usd_per_unit = bool(v.get("usd_per_unit", False))
        sanitized[code] = {
            "label": label,
            "spot": spot,
            "future": future,
            "usd_per_unit": usd_per_unit,
        }
    WATCHLIST_FILE.write_text(json.dumps(sanitized, indent=2), encoding="utf-8")


def get_spot_ticker_map(watchlist: dict[str, dict] | None = None) -> dict[str, str]:
    wl = watchlist if watchlist is not None else load_watchlist()
    mapping = {code: meta["spot"] for code, meta in wl.items() if meta.get("spot")}
    raw_override = os.getenv("YFINANCE_TICKER_MAP_JSON", "").strip()
    if raw_override:
        try:
            parsed = json.loads(raw_override)
            if isinstance(parsed, dict):
                for k, v in parsed.items():
                    code = normalize_code(k)
                    if v:
                        mapping[code] = str(v).strip()
        except json.JSONDecodeError:
            pass
    return mapping


def get_future_ticker_map(watchlist: dict[str, dict] | None = None) -> dict[str, str]:
    wl = watchlist if watchlist is not None else load_watchlist()
    return {
        code: (meta.get("future") or meta.get("spot") or "")
        for code, meta in wl.items()
        if (meta.get("future") or meta.get("spot"))
    }


def load_manifest() -> dict:
    try:
        return json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_manifest(manifest: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    MANIFEST_FILE.write_text(json.dumps(manifest, indent=2), encoding="utf-8")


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
    ALERT_CONFIG_FILE.write_text(json.dumps(config, indent=2), encoding="utf-8")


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


def download_changed_archives(
    years: int = 10,
    allowed_codes: list[str] | None = None,
) -> list[int]:
    """Download new or updated annual CFTC archives into persistent storage."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)

    manifest = load_manifest()
    updated_years: list[int] = []
    session = requests.Session()
    code_filter = {normalize_code(c) for c in (allowed_codes or []) if normalize_code(c)}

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

        # Optionally filter rows to allowed watchlist codes before saving
        if code_filter:
            try:
                raw_book = pd.read_excel(io.BytesIO(workbook_content), engine="xlrd")
                raw_book.columns = [str(c).strip() for c in raw_book.columns]
                if MARKET_CODE in raw_book.columns:
                    codes_norm = clean_market_code(raw_book[MARKET_CODE])
                    filtered_book = raw_book[codes_norm.isin(code_filter)].copy()
                    buf = io.BytesIO()
                    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
                        filtered_book.to_excel(writer, index=False, sheet_name="Sheet1")
                    dest = ARCHIVE_DIR / f"annual_{year}.xlsx"
                    with tempfile.NamedTemporaryFile(
                        dir=ARCHIVE_DIR, suffix=".xlsx", delete=False
                    ) as tmp:
                        tmp.write(buf.getvalue())
                        tmp_path = Path(tmp.name)
                    shutil.move(tmp_path, dest)
                    manifest[str(year)] = {
                        "url": url,
                        "sha256": digest,
                        "downloaded_at": datetime.now().isoformat(timespec="seconds"),
                        "filtered_codes": sorted(code_filter),
                    }
                    updated_years.append(year)
                    continue
            except Exception as exc:
                print(f"Code-filtered write fallback for {year}: {exc}")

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


def fetch_live_cftc_json(years: int = 10, allowed_codes: list[str] | None = None) -> pd.DataFrame:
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
    df = df.dropna(subset=[MARKET_CODE, REPORT_DATE])

    if allowed_codes:
        code_set = {normalize_code(c) for c in allowed_codes if normalize_code(c)}
        df = df[df[MARKET_CODE].isin(code_set)]

    return df


def load_history(
    full_columns: bool = False,
    years: int = 10,
    allowed_codes: list[str] | None = None,
) -> pd.DataFrame:
    """Load up to `years` of CFTC history from persistent storage for active codes."""
    frames: list[pd.DataFrame] = []
    cutoff_date = pd.Timestamp.now() - pd.DateOffset(years=max(1, years))
    code_set = {normalize_code(c) for c in (allowed_codes or []) if normalize_code(c)}

    usecols = None if full_columns else [
        MARKET_CODE,
        MARKET_NAME,
        REPORT_DATE,
        "Open_Interest_All",
        "NonComm_Positions_Long_All",
        "NonComm_Positions_Short_All",
        "Comm_Positions_Long_All",
        "Comm_Positions_Short_All",
    ]

    archive_files = sorted(
        list(ARCHIVE_DIR.glob("annual_*.xlsx")) + list(ARCHIVE_DIR.glob("annual_*.xls"))
    )
    for workbook in archive_files:
        try:
            engine = "openpyxl" if workbook.suffix.lower() == ".xlsx" else "xlrd"
            frame = pd.read_excel(workbook, engine=engine, usecols=usecols)
            frame.columns = [str(column).strip() for column in frame.columns]
            if MARKET_CODE not in frame.columns or REPORT_DATE not in frame.columns:
                continue

            frame[MARKET_CODE] = clean_market_code(frame[MARKET_CODE])
            if code_set:
                frame = frame[frame[MARKET_CODE].isin(code_set)]
            frame[REPORT_DATE] = pd.to_datetime(frame[REPORT_DATE], errors="coerce")
            frame = frame.dropna(subset=[MARKET_CODE, REPORT_DATE])
            frame = frame[frame[REPORT_DATE] >= cutoff_date]
            frames.append(frame)
        except Exception as exc:
            print(f"Unable to read {workbook.name}: {exc}")

    if not frames:
        live_df = fetch_live_cftc_json(years=years, allowed_codes=list(code_set) or None)
        if live_df.empty:
            return pd.DataFrame()
        frames.append(live_df[live_df[REPORT_DATE] >= cutoff_date])

    history = pd.concat(frames, ignore_index=True, sort=False)
    history = history.drop_duplicates([MARKET_CODE, REPORT_DATE], keep="last")
    return history.sort_values(
        [MARKET_CODE, REPORT_DATE],
        ascending=[True, False],
    ).reset_index(drop=True)


def _fetch_daily_price_series(
    ticker: str,
    start_dt: str,
    end_dt: str,
    usd_per_unit: bool = False,
) -> pd.Series:
    """Fetch daily close prices across a date range; invert only when usd_per_unit=True."""
    if not ticker:
        return pd.Series(dtype="float64")
    try:
        hist = yf.Ticker(ticker).history(start=start_dt, end=end_dt, auto_adjust=False)
    except Exception as exc:
        print(f"Yahoo Finance lookup failed for {ticker}: {exc}")
        return pd.Series(dtype="float64")

    if hist is None or hist.empty or "Close" not in hist.columns:
        return pd.Series(dtype="float64")

    closes = pd.to_numeric(hist["Close"], errors="coerce").dropna()
    if closes.empty:
        return pd.Series(dtype="float64")

    series = pd.Series(
        closes.values,
        index=pd.to_datetime(closes.index).tz_localize(None).normalize(),
    )
    series = series[~series.index.duplicated(keep="last")].sort_index()

    if usd_per_unit:
        # Only invert when series looks like USD per foreign unit (e.g., USDJPY ~ 150, USDCAD ~ 1.38)
        # If ticker already quotes XXX/USD (e.g., JPYUSD ~ 0.0067), keep as-is.
        median_val = float(series.median())
        if median_val > 1.05:
            series = 1.0 / series.replace(0.0, float("nan"))
            series = series.dropna()

    return series


def attach_tuesday_spot_prices(
    df: pd.DataFrame,
    codes: list[str] | None = None,
    ticker_map: dict[str, str] | None = None,
    watchlist: dict[str, dict] | None = None,
) -> pd.DataFrame:
    """Attach Spot Price, Future Price, and full-period historical price series."""
    out = df.copy()
    out["Spot_Ticker"] = ""
    out["Future_Ticker"] = ""
    out["Tuesday_Spot_Date"] = pd.NaT
    out["Tuesday_Spot_Price"] = pd.NA
    out["Spot_Price_Series"] = pd.NA
    out["Future_Price_Series"] = pd.NA

    if out.empty or "report_date_as_yyyy_mm_dd" not in out.columns:
        return out

    wl = watchlist if watchlist is not None else load_watchlist()
    spot_map = ticker_map or get_spot_ticker_map(wl)
    future_map = get_future_ticker_map(wl)

    target_set = {
        normalize_code(c)
        for c in (codes or list(wl.keys()) or list(spot_map.keys()))
        if normalize_code(c)
    }
    code_col = "cftc_contract_market_code"
    date_col = "report_date_as_yyyy_mm_dd"

    out[code_col] = clean_market_code(out[code_col])
    out[date_col] = pd.to_datetime(out[date_col], errors="coerce")

    relevant_codes = [c for c in target_set if c in set(out[code_col])]
    for code in relevant_codes:
        meta = wl.get(code, {})
        spot_ticker = spot_map.get(code) or meta.get("spot", "")
        future_ticker = future_map.get(code) or meta.get("future", spot_ticker)
        usd_per_unit = bool(meta.get("usd_per_unit", False))

        mask = out[code_col] == code
        dates = out.loc[mask, date_col].dropna()
        if dates.empty:
            continue

        start_dt = (dates.min() - pd.Timedelta(days=10)).strftime("%Y-%m-%d")
        end_dt = (dates.max() + pd.Timedelta(days=4)).strftime("%Y-%m-%d")

        spot_series = _fetch_daily_price_series(
            spot_ticker, start_dt, end_dt, usd_per_unit=usd_per_unit
        )
        future_series = _fetch_daily_price_series(
            future_ticker, start_dt, end_dt, usd_per_unit=usd_per_unit
        )

        # Store full-period series lookup for multi-date chart plotting
        spot_lookup = spot_series.to_dict() if not spot_series.empty else {}
        future_lookup = future_series.to_dict() if not future_series.empty else {}

        for idx in out.index[mask]:
            rep_dt = out.at[idx, date_col]
            if pd.isna(rep_dt):
                continue
            rep_norm = pd.Timestamp(rep_dt).normalize()

            # Tuesday on or immediately preceding report date for snapshot spot price
            days_since_tue = (rep_norm.weekday() - 1) % 7
            target_tue = rep_norm - pd.Timedelta(days=days_since_tue)

            out.at[idx, "Spot_Ticker"] = spot_ticker
            out.at[idx, "Future_Ticker"] = future_ticker

            if not spot_series.empty:
                eligible_spot = spot_series[spot_series.index <= target_tue + pd.Timedelta(days=1)]
                if eligible_spot.empty:
                    eligible_spot = spot_series[spot_series.index <= rep_norm + pd.Timedelta(days=2)]
                if not eligible_spot.empty:
                    best_dt = eligible_spot.index[-1]
                    out.at[idx, "Tuesday_Spot_Date"] = best_dt
                    out.at[idx, "Tuesday_Spot_Price"] = float(eligible_spot.iloc[-1])

                # Price aligned to report date (or nearest prior trading day within 5 days)
                rep_eligible = spot_series[
                    (spot_series.index <= rep_norm + pd.Timedelta(days=1))
                    & (spot_series.index >= rep_norm - pd.Timedelta(days=6))
                ]
                if not rep_eligible.empty:
                    out.at[idx, "Spot_Price_Series"] = float(rep_eligible.iloc[-1])
                elif spot_lookup:
                    out.at[idx, "Spot_Price_Series"] = pd.NA

            if not future_series.empty:
                fut_eligible = future_series[
                    (future_series.index <= rep_norm + pd.Timedelta(days=1))
                    & (future_series.index >= rep_norm - pd.Timedelta(days=6))
                ]
                if not fut_eligible.empty:
                    out.at[idx, "Future_Price_Series"] = float(fut_eligible.iloc[-1])

    return out


def fetch_period_price_history(
    code: str,
    start_dt: date | pd.Timestamp,
    end_dt: date | pd.Timestamp,
    watchlist: dict[str, dict] | None = None,
) -> tuple[pd.Series, pd.Series, str, str]:
    """Fetch full daily spot and future price series across [start_dt, end_dt] for charting."""
    wl = watchlist if watchlist is not None else load_watchlist()
    norm_code = normalize_code(code)
    meta = wl.get(norm_code, {})
    spot_ticker = get_spot_ticker_map(wl).get(norm_code) or meta.get("spot", "")
    future_ticker = get_future_ticker_map(wl).get(norm_code) or meta.get("future", spot_ticker)
    usd_per_unit = bool(meta.get("usd_per_unit", False))

    s_str = (pd.Timestamp(start_dt) - pd.Timedelta(days=5)).strftime("%Y-%m-%d")
    e_str = (pd.Timestamp(end_dt) + pd.Timedelta(days=2)).strftime("%Y-%m-%d")

    spot_s = _fetch_daily_price_series(spot_ticker, s_str, e_str, usd_per_unit=usd_per_unit)
    fut_s = _fetch_daily_price_series(future_ticker, s_str, e_str, usd_per_unit=usd_per_unit)

    start_ts = pd.Timestamp(start_dt).normalize()
    end_ts = pd.Timestamp(end_dt).normalize()

    if not spot_s.empty:
        spot_s = spot_s[(spot_s.index >= start_ts) & (spot_s.index <= end_ts)]
    if not fut_s.empty:
        fut_s = fut_s[(fut_s.index >= start_ts) & (fut_s.index <= end_ts)]

    return spot_s, fut_s, spot_ticker, future_ticker


def make_excel(
    history_df: pd.DataFrame,
    codes: list[str] | None = None,
    start: date | None = None,
    end: date | None = None,
    latest_week_only: bool = True,
) -> bytes:
    """Export CoT data matching Header.xls (A-DX) with Spot Price in DW and Future Price in DX."""
    if history_df is None or history_df.empty:
        raise ValueError("No CoT data available to export.")

    df = history_df.copy()
    df["cftc_contract_market_code"] = clean_market_code(df["cftc_contract_market_code"])
    df["report_date_as_yyyy_mm_dd"] = pd.to_datetime(
        df["report_date_as_yyyy_mm_dd"], errors="coerce"
    )
    df = df.dropna(subset=["cftc_contract_market_code", "report_date_as_yyyy_mm_dd"])

    if codes:
        selected_codes = {normalize_code(c) for c in codes if normalize_code(c)}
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

    df = df.sort_values(
        ["cftc_contract_market_code", "report_date_as_yyyy_mm_dd"],
        ascending=[True, False],
    ).reset_index(drop=True)

    # Map existing/standard columns into the exact 128 CFTC_EXPORT_COLUMNS sequence (A..DX)
    export_df = pd.DataFrame(index=df.index)

    direct_aliases: dict[str, list[str]] = {
        "Market_and_Exchange_Names": ["Market_and_Exchange_Names", "market_and_exchange_names"],
        "As_of_Date_In_Form_YYMMDD": ["As_of_Date_In_Form_YYMMDD"],
        "Report_Date_as_MM_DD_YYYY": ["Report_Date_as_MM_DD_YYYY"],
        "CFTC_Contract_Market_Code": ["CFTC_Contract_Market_Code", "cftc_contract_market_code"],
        "CFTC_Market_Code": ["CFTC_Market_Code"],
        "CFTC_Region_Code": ["CFTC_Region_Code"],
        "CFTC_Commodity_Code": ["CFTC_Commodity_Code"],
        "Open_Interest_All": ["Open_Interest_All", "open_interest_all"],
        "NonComm_Positions_Long_All": ["NonComm_Positions_Long_All", "noncomm_positions_long_all"],
        "NonComm_Positions_Short_All": ["NonComm_Positions_Short_All", "noncomm_positions_short_all"],
        "Comm_Positions_Long_All": ["Comm_Positions_Long_All", "comm_positions_long_all"],
        "Comm_Positions_Short_All": ["Comm_Positions_Short_All", "comm_positions_short_all"],
        "Spot Price": ["Spot_Price_Series", "Tuesday_Spot_Price", "Spot Price"],
        "Future Price": ["Future_Price_Series", "Future Price"],
    }

    for col_name in CFTC_EXPORT_COLUMNS:
        candidates = direct_aliases.get(col_name, [col_name])
        matched_series = None
        for cand in candidates:
            if cand in df.columns:
                matched_series = df[cand]
                break
        if matched_series is not None:
            export_df[col_name] = matched_series
        else:
            export_df[col_name] = ""

    # Populate formatted dates if missing
    if export_df["Report_Date_as_MM_DD_YYYY"].astype(str).eq("").all():
        export_df["Report_Date_as_MM_DD_YYYY"] = df["report_date_as_yyyy_mm_dd"].dt.strftime(
            "%Y-%m-%d"
        )
    if export_df["As_of_Date_In_Form_YYMMDD"].astype(str).eq("").all():
        export_df["As_of_Date_In_Form_YYMMDD"] = df["report_date_as_yyyy_mm_dd"].dt.strftime(
            "%y%m%d"
        )

    export_df = export_df.reindex(columns=CFTC_EXPORT_COLUMNS)

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        export_df.to_excel(writer, sheet_name="All_Markets", index=False)
        ws_all = writer.sheets["All_Markets"]
        ws_all.freeze_panes = "A2"
        ws_all.auto_filter.ref = ws_all.dimensions
        for cell in ws_all[1]:
            cell.font = Font(bold=True)

        grouped_codes = export_df["CFTC_Contract_Market_Code"].astype(str)
        for code, idx_grp in export_df.groupby(grouped_codes, sort=True):
            sheet_name = f"COT_{str(code)[-10:]}"[:31]
            idx_grp.to_excel(writer, sheet_name=sheet_name, index=False)
            ws = writer.sheets[sheet_name]
            ws.freeze_panes = "A2"
            for cell in ws[1]:
                cell.font = Font(bold=True)

    return output.getvalue()
