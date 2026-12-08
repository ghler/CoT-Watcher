from __future__ import annotations

import hashlib
import io
import json
import shutil
import tempfile
import zipfile
from datetime import date, datetime
from pathlib import Path
import re
from urllib.parse import urljoin

import pandas as pd
import requests

DATA_DIR = Path("/data")
ARCHIVE_DIR = DATA_DIR / "cftc_archives"
MANIFEST_FILE = DATA_DIR / "archive_manifest.json"

HISTORICAL_INDEX_URL = (
    "https://www.cftc.gov/MarketReports/"
    "CommitmentsofTraders/HistoricalCompressed/index.htm"
)

TARGET_CODES = [
    "043602", "067411", "067651", "084691", "088691",
    "090741", "092741", "095741", "096742", "097741",
    "098662", "099741", "112741", "134741", "232741",
    "299741",
]

HEADERS = {
    "User-Agent": "CoT-Watcher/1.0",
    "Accept": "application/zip,application/octet-stream,*/*",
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


def discover_annual_archives(
    session: requests.Session | None = None,
) -> dict[int, str]:
    """Find annual legacy-futures Excel zip files on CFTC's official index."""
    client = session or requests.Session()
    response = client.get(HISTORICAL_INDEX_URL, headers=HEADERS, timeout=30)
    response.raise_for_status()

    found: dict[int, str] = {}

    for match in ARCHIVE_LINK_PATTERN.finditer(response.text):
        relative_url = match.group(1).split("?")[0]
        year_match = YEAR_PATTERN.search(relative_url)

        if not year_match:
            continue

        year = int(year_match.group(1))
        found[year] = urljoin(HISTORICAL_INDEX_URL, relative_url)

    current_year = datetime.now().year

    # This fallback is useful when CFTC updates link markup. The download
    # step still verifies HTTP status and archive contents.
    for year in range(current_year - 9, current_year + 1):
        found.setdefault(
            year,
            f"https://www.cftc.gov/files/dea/history/"
            f"dea_fut_xls_{year}.zip",
        )

    # The historical requirement is ten years. Later we can extend this
    # intentionally if CFTC archive availability requires it.
    return {
        year: url
        for year, url in sorted(found.items())
        if current_year - 9 <= year <= current_year
    }


def download_changed_archives() -> list[int]:
    """Download new or revised annual CFTC archives.

    A downloaded archive is considered changed only when:
    - it is missing locally, or
    - its downloaded ZIP SHA-256 differs from the manifest value.
    """
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)

    manifest = load_manifest()
    updated_years: list[int] = []
    session = requests.Session()

    for year, url in discover_annual_archives(session).items():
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

        if (
            previous.get("sha256") == digest
            and (ARCHIVE_DIR / f"annual_{year}.xls").exists()
        ):
            continue

        try:
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                xls_members = [
                    name
                    for name in archive.namelist()
                    if Path(name).name.lower().endswith(".xls")
                ]

                if not xls_members:
                    raise ValueError(
                        f"No .xls workbook found in CFTC archive for {year}"
                    )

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

        destination = ARCHIVE_DIR / f"annual_{year}.xls"
        shutil.move(temporary_path, destination)

        manifest[str(year)] = {
            "url": url,
            "sha256": digest,
            "downloaded_at": datetime.now().isoformat(timespec="seconds"),
        }
        updated_years.append(year)

    save_manifest(manifest)
    return updated_years


def load_history(full_columns: bool = False) -> pd.DataFrame:
    """Load annual CFTC workbooks from the persistent /data volume."""
    frames: list[pd.DataFrame] = []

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

            if MARKET_CODE not in frame.columns:
                continue
            if REPORT_DATE not in frame.columns:
                continue

            frame[MARKET_CODE] = clean_market_code(frame[MARKET_CODE])
            frame[REPORT_DATE] = pd.to_datetime(
                frame[REPORT_DATE],
                errors="coerce",
            )
            frame = frame.dropna(subset=[MARKET_CODE, REPORT_DATE])
            frames.append(frame)
        except Exception as exc:
            print(f"Unable to read {workbook.name}: {exc}")

    if not frames:
        return pd.DataFrame()

    history = pd.concat(frames, ignore_index=True, sort=False)
    history = history.drop_duplicates(
        [MARKET_CODE, REPORT_DATE],
        keep="last",
    )

    return history.sort_values(
        [MARKET_CODE, REPORT_DATE],
        ascending=[True, False],
    ).reset_index(drop=True)


def make_excel(
    codes: list[str],
    start: date,
    end: date,
) -> bytes:
    """Preserve source headers/order and export newest reports first."""
    history = load_history(full_columns=True)

    if history.empty:
        raise ValueError(
            "No CFTC workbook data is available. Trigger a manual refresh "
            "or wait for the Friday 19:00 updater."
        )

    source_columns = list(history.columns)
    selected_codes = clean_market_code(pd.Series(codes)).tolist()

    selected = history[
        history[MARKET_CODE].isin(selected_codes)
        & history[REPORT_DATE].dt.date.between(start, end)
    ].copy()

    if selected.empty:
        raise ValueError("No records match the selected market codes and dates.")

    selected = selected.sort_values(
        [MARKET_CODE, REPORT_DATE],
        ascending=[True, False],
    )

    from io import BytesIO
    from openpyxl.styles import Font

    output = BytesIO()

    with pd.ExcelWriter(
        output,
        engine="openpyxl",
        date_format="yyyy-mm-dd",
    ) as writer:
        selected[source_columns].to_excel(
            writer,
            sheet_name="COT Data",
            index=False,
        )

        worksheet = writer.sheets["COT Data"]
        worksheet.freeze_panes = "A2"
        worksheet.auto_filter.ref = worksheet.dimensions

        for cell in worksheet[1]:
            cell.font = Font(bold=True)

    return output.getvalue()
