import os
import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
from plotly.subplots import make_subplots
import json
from datetime import datetime
from pathlib import Path

st.set_page_config(
    layout="wide",
    page_title="Institutional Macro COT Engine",
    page_icon="🎯",
)

st.title("🎯 Institutional Macro Trend & COT Positioning Engine")
st.caption(
    "Live CFTC Legacy Futures Only data • Automatic market discovery • "
    "Positioning scanner • Extreme/reversal monitoring"
)

CFTC_BASE_URL = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"

# Original 16-market universe retained as the default core watchlist.
CORE_CODES = [
    "043602", "067411", "067651", "084691", "088691", "090741",
    "092741", "095741", "096742", "097741", "098662", "099741",
    "112741", "134741", "232741", "299741",
]

ROLLING_WEEKS = 156
FETCH_YEARS = 5
API_TOKEN = os.getenv("CFTC_APP_TOKEN", "").strip()

REQUIRED_COLUMNS = [
    "market_and_exchange_names",
    "report_date_as_yyyy_mm_dd",
    "contract_market_name",
    "cftc_contract_market_code",
    "commodity",
    "commodity_subgroup_name",
    "commodity_group_name",
    "open_interest_all",
    "noncomm_positions_long_all",
    "noncomm_positions_short_all",
    "comm_positions_long_all",
    "comm_positions_short_all",
]

NUMERIC_COLUMNS = [
    "open_interest_all",
    "noncomm_positions_long_all",
    "noncomm_positions_short_all",
    "comm_positions_long_all",
    "comm_positions_short_all",
]


def _headers():
    headers = {
        "Accept": "application/json",
        "User-Agent": "Institutional-Macro-COT-Engine/3.0",
    }
    if API_TOKEN:
        headers["X-App-Token"] = API_TOKEN
    return headers


def _get_json(params):
    response = requests.get(
        CFTC_BASE_URL,
        params=params,
        headers=_headers(),
        timeout=45,
    )
    response.raise_for_status()
    return response.json()


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_recent_universe():
    """Discover the current live market universe from the CFTC dataset."""
    params = {
        "$limit": 5000,
        "$order": "report_date_as_yyyy_mm_dd DESC",
        "$select": (
            "market_and_exchange_names,report_date_as_yyyy_mm_dd,"
            "contract_market_name,cftc_contract_market_code,commodity,"
            "commodity_subgroup_name,commodity_group_name"
        ),
    }

    records = _get_json(params)
    if not records:
        raise ValueError("CFTC returned no market-universe records.")

    df = pd.DataFrame.from_records(records)
    df.columns = [str(c).strip().lower() for c in df.columns]
    df["report_date_as_yyyy_mm_dd"] = pd.to_datetime(
        df["report_date_as_yyyy_mm_dd"], errors="coerce"
    )
    df["cftc_contract_market_code"] = (
        df["cftc_contract_market_code"].astype(str).str.strip()
    )

    return (
        df.dropna(subset=["report_date_as_yyyy_mm_dd"])
        .sort_values(
            ["cftc_contract_market_code", "report_date_as_yyyy_mm_dd"],
            ascending=[True, False],
        )
        .drop_duplicates("cftc_contract_market_code", keep="first")
        .reset_index(drop=True)
    )


@st.cache_data(ttl=21600, show_spinner=False)
def fetch_historical_data(start_date_iso):
    """Fetch five years of history in pages from the CFTC public API."""
    records_all = []
    offset = 0
    page_size = 20000

    while True:
        params = {
            "$limit": page_size,
            "$offset": offset,
            "$order": "report_date_as_yyyy_mm_dd ASC",
            "$where": f"report_date_as_yyyy_mm_dd >= '{start_date_iso}T00:00:00'",
            "$select": ",".join(REQUIRED_COLUMNS),
        }

        records = _get_json(params)
        if not records:
            break

        records_all.extend(records)

        if len(records) < page_size:
            break

        offset += page_size

        # Protection against an unexpected runaway API response.
        if offset >= 250000:
            break

    if not records_all:
        raise ValueError(
            "CFTC returned no historical records for the requested period."
        )

    return pd.DataFrame.from_records(records_all)


def prepare_data(df):
    df = df.copy()
    df.columns = [str(c).strip().lower() for c in df.columns]

    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(
            "The CFTC response is missing required fields: "
            + ", ".join(missing)
        )

    df["cftc_contract_market_code"] = (
        df["cftc_contract_market_code"].astype(str).str.strip()
    )
    df["report_date_as_yyyy_mm_dd"] = pd.to_datetime(
        df["report_date_as_yyyy_mm_dd"], errors="coerce"
    )

    for col in NUMERIC_COLUMNS:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df = df.dropna(
        subset=[
            "cftc_contract_market_code",
            "report_date_as_yyyy_mm_dd",
            *NUMERIC_COLUMNS,
        ]
    )

    df = (
        df.sort_values(
            ["cftc_contract_market_code", "report_date_as_yyyy_mm_dd"]
        )
        .drop_duplicates(
            ["cftc_contract_market_code", "report_date_as_yyyy_mm_dd"],
            keep="last",
        )
        .reset_index(drop=True)
    )

    df["Net_NonComm"] = (
        df["noncomm_positions_long_all"]
        - df["noncomm_positions_short_all"]
    )
    df["Net_Comm"] = (
        df["comm_positions_long_all"]
        - df["comm_positions_short_all"]
    )

    grouped = df.groupby("cftc_contract_market_code")["Net_NonComm"]
    df["Net_NonComm_Change"] = grouped.diff(1)
    df["Net_NonComm_3W_Momentum"] = grouped.diff(3)
    df["Net_NonComm_13W_Change"] = grouped.diff(13)
    df["Net_NonComm_26W_Change"] = grouped.diff(26)

    oi = df["open_interest_all"].replace(0, pd.NA)

    df["Net_NonComm_Pct_OI"] = (
        df["Net_NonComm"] / oi
    ) * 100
    df["NonComm_Long_Pct"] = (
        df["noncomm_positions_long_all"] / oi
    ) * 100
    df["NonComm_Short_Pct"] = (
        df["noncomm_positions_short_all"] / oi
    ) * 100
    df["Comm_Long_Pct"] = (
        df["comm_positions_long_all"] / oi
    ) * 100
    df["Comm_Short_Pct"] = (
        df["comm_positions_short_all"] / oi
    ) * 100

    rolling_min = grouped.transform(
        lambda x: x.rolling(ROLLING_WEEKS, min_periods=10).min()
    )
    rolling_max = grouped.transform(
        lambda x: x.rolling(ROLLING_WEEKS, min_periods=10).max()
    )

    df["3Y_Min_Net_NonComm"] = rolling_min
    df["3Y_Max_Net_NonComm"] = rolling_max

    width = (rolling_max - rolling_min).replace(0, pd.NA)
    df["COT_Index_Pct"] = (
        (df["Net_NonComm"] - rolling_min) / width
    ) * 100
    df["COT_Index_Pct"] = df["COT_Index_Pct"].fillna(50).clip(0, 100)
    df["COT_Index_WoW_Change"] = (
        df.groupby("cftc_contract_market_code")["COT_Index_Pct"].diff(1)
    )

    df["Positioning_State"] = pd.cut(
        df["COT_Index_Pct"],
        bins=[-0.01, 10, 30, 70, 90, 100.01],
        labels=[
            "Extreme Bearish",
            "Bearish",
            "Neutral",
            "Bullish",
            "Extreme Bullish",
        ],
    )

    return df


@st.cache_data(ttl=21600, show_spinner=False)
def load_cftc_data(start_date_iso):
    return prepare_data(fetch_historical_data(start_date_iso))


with st.sidebar:
    st.header("⚙️ Controls")

    if st.button("🔄 Refresh CFTC Data", use_container_width=True):
    try:
        from cot_data import download_changed_archives

        updated_years = download_changed_archives()
        if updated_years:
            st.success(
                f"CFTC archives updated for: {', '.join(map(str, updated_years))}"
            )
        else:
            st.success("CFTC check completed; no archive revisions detected.")
    except Exception as exc:
        st.error(f"CFTC refresh failed: {exc}")

    fetch_recent_universe.clear()
    status_file = Path("/data/updater_status.json")

if status_file.exists():
    try:
        status = json.loads(status_file.read_text(encoding="utf-8"))
        checked_at = status.get("checked_at_eastern", "Unknown")
        result = status.get("result", "Unknown")
        st.caption(f"Scheduled updater: {result} • Last check: {checked_at}")
    except json.JSONDecodeError:
        st.caption("Scheduled updater status unavailable.")
else:
    st.caption("Scheduled updater has not recorded a status yet.")
        fetch_recent_universe.clear()
        fetch_historical_data.clear()
        load_cftc_data.clear()
        st.rerun()

    st.caption(
        "Direct CFTC feed."
        "Historical cache: 6 hours."
    )

try:
    universe = fetch_recent_universe()
    latest_report_date = universe["report_date_as_yyyy_mm_dd"].max()
    start_date = (
        latest_report_date - pd.DateOffset(years=FETCH_YEARS)
    ).date()

    data = load_cftc_data(str(start_date))

except requests.exceptions.Timeout:
    st.error(
        "🛑 The CFTC API timed out. Check your internet connection "
        "and use the refresh button."
    )
    st.stop()

except requests.exceptions.HTTPError as exc:
    status = exc.response.status_code if exc.response is not None else "unknown"
    if status == 429:
        st.error(
            "🛑 CFTC rate limit reached. Wait a little while, then "
            "refresh. A CFTC_APP_TOKEN can provide a separate API quota."
        )
    else:
        st.error(f"🛑 CFTC API returned HTTP {status}.")
    st.stop()

except requests.exceptions.RequestException as exc:
    st.error(f"🛑 Unable to connect to CFTC: {exc}")
    st.stop()

except Exception as exc:
    st.error(f"🛑 Error loading CFTC data: {exc}")
    st.stop()

if data.empty:
    st.error("🛑 No COT observations are available.")
    st.stop()


# =============================================================================
# WEEKLY INSTITUTIONAL ALERT ENGINE
# =============================================================================

def build_alert_snapshot(history, market_universe):
    """Create one current row per market plus previous-week context and scores.

    Signal logic is an analytical heuristic built for this dashboard. It is not
    a CFTC classification or investment recommendation.
    """
    ordered = history.sort_values(
        ["cftc_contract_market_code", "report_date_as_yyyy_mm_dd"]
    ).copy()

    g = ordered.groupby("cftc_contract_market_code")
    ordered["Prev_COT_Index_Pct"] = g["COT_Index_Pct"].shift(1)
    ordered["Prev_Net_NonComm"] = g["Net_NonComm"].shift(1)
    ordered["Prev_3W_Momentum"] = g["Net_NonComm_3W_Momentum"].shift(1)
    ordered["Fresh_COT_Move"] = (
        ordered["COT_Index_Pct"] - ordered["Prev_COT_Index_Pct"]
    )

    current = ordered.groupby("cftc_contract_market_code").tail(1).copy()

    meta_cols = [
        "cftc_contract_market_code",
        "market_and_exchange_names",
        "contract_market_name",
        "commodity",
        "commodity_subgroup_name",
        "commodity_group_name",
    ]
    market_meta = market_universe[meta_cols].drop_duplicates(
        "cftc_contract_market_code"
    )

    current = current.merge(
        market_meta,
        on="cftc_contract_market_code",
        how="left",
        suffixes=("", "_meta"),
    )

    # -------------------------------------------------------------------------
    # Fresh reversal definitions
    # -------------------------------------------------------------------------
    current["Fresh_Bullish_Reversal"] = (
        (current["Prev_COT_Index_Pct"] <= 20)
        & (current["COT_Index_Pct"] >= current["Prev_COT_Index_Pct"] + 8)
        & (current["Net_NonComm_3W_Momentum"] > 0)
    )

    current["Fresh_Bearish_Reversal"] = (
        (current["Prev_COT_Index_Pct"] >= 80)
        & (current["COT_Index_Pct"] <= current["Prev_COT_Index_Pct"] - 8)
        & (current["Net_NonComm_3W_Momentum"] < 0)
    )

    # Secondary reversal condition: transition through the 30/70 zones with
    # meaningful 3-week flow confirmation.
    current["Emerging_Bullish_Reversal"] = (
        (current["Prev_COT_Index_Pct"] < 30)
        & (current["COT_Index_Pct"] >= 30)
        & (current["Net_NonComm_3W_Momentum"] > 0)
        & (~current["Fresh_Bullish_Reversal"])
    )
    current["Emerging_Bearish_Reversal"] = (
        (current["Prev_COT_Index_Pct"] > 70)
        & (current["COT_Index_Pct"] <= 70)
        & (current["Net_NonComm_3W_Momentum"] < 0)
        & (~current["Fresh_Bearish_Reversal"])
    )

    # -------------------------------------------------------------------------
    # Cross-market flow normalization
    # -------------------------------------------------------------------------
    # Raw contract changes are not comparable across markets. Normalize the
    # current 3-week change by each market's rolling one-week flow volatility.
    weekly_change = ordered["Net_NonComm_Change"]
    rolling_flow_std = weekly_change.groupby(
        ordered["cftc_contract_market_code"]
    ).transform(
        lambda x: x.rolling(52, min_periods=12).std()
    )
    ordered["Flow_Std_52W"] = rolling_flow_std

    latest_flow_std = ordered.groupby("cftc_contract_market_code").tail(1)[
        ["cftc_contract_market_code", "Flow_Std_52W"]
    ]
    current = current.merge(
        latest_flow_std,
        on="cftc_contract_market_code",
        how="left",
        suffixes=("", "_latest"),
    )

    current["Flow_Z"] = (
        current["Net_NonComm_3W_Momentum"]
        / current["Flow_Std_52W"].replace(0, pd.NA)
    )
    current["Flow_Z"] = current["Flow_Z"].replace([float("inf"), float("-inf")], pd.NA)

    # Cross-sectional 0-100 score. Percentile rank reduces the bias toward
    # markets with larger contract-unit counts.
    current["Flow_Abs_PctRank"] = (
        current["Flow_Z"].abs()
        .rank(pct=True)
        .fillna(0)
        * 100
    )

    # -------------------------------------------------------------------------
    # Component scores
    # -------------------------------------------------------------------------
    current["Extreme_Score"] = (
        (current["COT_Index_Pct"] - 50).abs() / 50 * 40
    ).clip(0, 40)

    current["Reversal_Score"] = (
        current["Fresh_COT_Move"].abs().fillna(0) * 3
    ).clip(0, 30)
    current.loc[~(
        current["Fresh_Bullish_Reversal"]
        | current["Fresh_Bearish_Reversal"]
    ), "Reversal_Score"] *= 0.35

    current["Flow_Score"] = (
        current["Flow_Abs_PctRank"] / 100 * 20
    ).clip(0, 20)

    current["Persistence_Score"] = 0.0
    current.loc[
        (current["COT_Index_Pct"] >= 70)
        & (current["Net_NonComm_13W_Change"] > 0),
        "Persistence_Score",
    ] = 10
    current.loc[
        (current["COT_Index_Pct"] <= 30)
        & (current["Net_NonComm_13W_Change"] < 0),
        "Persistence_Score",
    ] = 10

    current["Signal_Strength"] = (
        current["Extreme_Score"]
        + current["Reversal_Score"]
        + current["Flow_Score"]
        + current["Persistence_Score"]
    ).clip(0, 100)

    # -------------------------------------------------------------------------
    # Direction / alert labels
    # -------------------------------------------------------------------------
    current["Bias"] = "Neutral"
    current.loc[current["COT_Index_Pct"] >= 70, "Bias"] = "Bullish"
    current.loc[current["COT_Index_Pct"] <= 30, "Bias"] = "Bearish"

    current["Alert_Type"] = "Monitor"
    current.loc[
        current["COT_Index_Pct"] >= 90, "Alert_Type"
    ] = "🔥 Extreme Bullish"
    current.loc[
        current["COT_Index_Pct"] <= 10, "Alert_Type"
    ] = "🧊 Extreme Bearish"
    current.loc[
        current["Emerging_Bullish_Reversal"], "Alert_Type"
    ] = "↗️ Emerging Bullish Reversal"
    current.loc[
        current["Emerging_Bearish_Reversal"], "Alert_Type"
    ] = "↘️ Emerging Bearish Reversal"
    current.loc[
        current["Fresh_Bullish_Reversal"], "Alert_Type"
    ] = "🚨 Fresh Bullish Reversal"
    current.loc[
        current["Fresh_Bearish_Reversal"], "Alert_Type"
    ] = "🚨 Fresh Bearish Reversal"

    current["Priority"] = pd.cut(
        current["Signal_Strength"],
        bins=[-0.01, 25, 50, 70, 85, 100.01],
        labels=["Low", "Watch", "Actionable", "High", "Critical"],
    )

    return current


snapshot = build_alert_snapshot(data, universe)


# =============================================================================
# TOP-OF-DASHBOARD PRIORITY ALERTS
# =============================================================================

st.subheader("🚨 Weekly Institutional Positioning Alerts")
st.caption(
    "Signal strength is a model-derived 0–100 heuristic combining positioning "
    "extremeness, fresh reversal evidence, normalized 3-week flow, and trend persistence. "
    "It is not a CFTC signal or a trading recommendation."
)

priority_alerts = snapshot[
    (snapshot["Signal_Strength"] >= 50)
    | snapshot["Fresh_Bullish_Reversal"]
    | snapshot["Fresh_Bearish_Reversal"]
].copy().sort_values(
    ["Signal_Strength", "COT_Index_Pct"],
    ascending=[False, False],
)

if priority_alerts.empty:
    st.info("No high-priority positioning alerts are present in the latest CFTC report.")
else:
    top = priority_alerts.head(12).copy()
    alert_cols = st.columns(4)

    for idx, (_, row) in enumerate(top.iterrows()):
        with alert_cols[idx % 4]:
            title = str(row["market_and_exchange_names"])
            signal = str(row["Alert_Type"])
            score = float(row["Signal_Strength"])
            cot_value = float(row["COT_Index_Pct"])
            flow = row["Net_NonComm_3W_Momentum"]
            flow_txt = "n/a" if pd.isna(flow) else f"{float(flow):+,.0f}"

            if score >= 85:
                st.error(
                    f"**{title}**\n\n"
                    f"{signal}\n\n"
                    f"Score **{score:.0f}/100** • COT **{cot_value:.1f}%** • 3W **{flow_txt}**"
                )
            elif score >= 70:
                st.warning(
                    f"**{title}**\n\n"
                    f"{signal}\n\n"
                    f"Score **{score:.0f}/100** • COT **{cot_value:.1f}%** • 3W **{flow_txt}**"
                )
            else:
                st.info(
                    f"**{title}**\n\n"
                    f"{signal}\n\n"
                    f"Score **{score:.0f}/100** • COT **{cot_value:.1f}%** • 3W **{flow_txt}**"
                )


scanner_tab, detail_tab, data_tab = st.tabs(
    ["🔎 Market Scanner", "📈 Market Deep Dive", "📋 Data Explorer"]
)


with scanner_tab:
    st.subheader("🔎 Institutional COT Market Scanner")
    st.write(
        "All markets found in the live CFTC universe can be filtered and "
        "ranked by positioning regime or recent speculative flow."
    )

    c1, c2, c3, c4 = st.columns(4)

    with c1:
        group_options = ["All"] + sorted(
            snapshot["commodity_group_name"]
            .dropna()
            .astype(str)
            .unique()
            .tolist()
        )
        selected_group = st.selectbox("Commodity Group", group_options)

    with c2:
        search_text = st.text_input(
            "Market Search",
            placeholder="Gold, Crude, S&P, Euro...",
        )

    with c3:
        rank_choice = st.selectbox(
            "Rank By",
            [
                "Signal Strength",
                "COT Index",
                "3-Week Momentum",
                "13-Week Change",
                "26-Week Change",
                "Net Speculator Position",
            ],
        )

    with c4:
        signal_filter = st.selectbox(
            "Signal Filter",
            [
                "All",
                "Extreme Only",
                "Divergences Only",
                "Bullish / Extreme Bullish",
                "Bearish / Extreme Bearish",
            ],
        )

    filtered = snapshot.copy()

    if selected_group != "All":
        filtered = filtered[
            filtered["commodity_group_name"].astype(str) == selected_group
        ]

    if search_text.strip():
        q = search_text.strip().lower()
        haystack = (
            filtered["market_and_exchange_names"].fillna("").astype(str)
            + " "
            + filtered["contract_market_name"].fillna("").astype(str)
            + " "
            + filtered["commodity"].fillna("").astype(str)
        ).str.lower()
        filtered = filtered[haystack.str.contains(q, na=False)]

    if signal_filter == "Extreme Only":
        filtered = filtered[
            (filtered["COT_Index_Pct"] <= 10)
            | (filtered["COT_Index_Pct"] >= 90)
        ]
    elif signal_filter == "Divergences Only":
        filtered = filtered[
            (
                (filtered["COT_Index_Pct"] <= 30)
                & (filtered["Net_NonComm_3W_Momentum"] > 0)
            )
            | (
                (filtered["COT_Index_Pct"] >= 70)
                & (filtered["Net_NonComm_3W_Momentum"] < 0)
            )
        ]
    elif signal_filter == "Bullish / Extreme Bullish":
        filtered = filtered[filtered["COT_Index_Pct"] >= 70]
    elif signal_filter == "Bearish / Extreme Bearish":
        filtered = filtered[filtered["COT_Index_Pct"] <= 30]

    rank_map = {
        "Signal Strength": "Signal_Strength",
        "COT Index": "COT_Index_Pct",
        "3-Week Momentum": "Net_NonComm_3W_Momentum",
        "13-Week Change": "Net_NonComm_13W_Change",
        "26-Week Change": "Net_NonComm_26W_Change",
        "Net Speculator Position": "Net_NonComm",
    }
    filtered = filtered.sort_values(
        rank_map[rank_choice], ascending=False
    )

    extreme_count = int(
        (
            (filtered["COT_Index_Pct"] <= 10)
            | (filtered["COT_Index_Pct"] >= 90)
        ).sum()
    )
    bullish_div = int(
        (
            (filtered["COT_Index_Pct"] <= 30)
            & (filtered["Net_NonComm_3W_Momentum"] > 0)
        ).sum()
    )
    bearish_div = int(
        (
            (filtered["COT_Index_Pct"] >= 70)
            & (filtered["Net_NonComm_3W_Momentum"] < 0)
        ).sum()
    )

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Markets", f"{len(filtered):,}")
    m2.metric("Extreme", f"{extreme_count:,}")
    m3.metric("Bullish Divergence", f"{bullish_div:,}")
    m4.metric("Bearish Divergence", f"{bearish_div:,}")

    scanner_cols = [
        "market_and_exchange_names",
        "commodity_group_name",
        "commodity_subgroup_name",
        "COT_Index_Pct",
        "Net_NonComm",
        "Net_NonComm_3W_Momentum",
        "Net_NonComm_13W_Change",
        "Net_NonComm_26W_Change",
        "Net_NonComm_Pct_OI",
        "Signal_Strength",
        "Priority",
        "Bias",
        "Alert_Type",
    ]

    scanner_df = filtered[scanner_cols].rename(
        columns={
            "market_and_exchange_names": "Market",
            "commodity_group_name": "Group",
            "commodity_subgroup_name": "Subgroup",
            "COT_Index_Pct": "COT Index %",
            "Net_NonComm": "Net Spec Position",
            "Net_NonComm_3W_Momentum": "3W Momentum",
            "Net_NonComm_13W_Change": "13W Change",
            "Net_NonComm_26W_Change": "26W Change",
            "Net_NonComm_Pct_OI": "Net Spec % OI",
            "Signal_Strength": "Signal Strength",
            "Priority": "Priority",
            "Bias": "Bias",
            "Alert_Type": "Alert",
        }
    )

    st.dataframe(
        scanner_df.style.format(
            {
                "COT Index %": "{:.1f}%",
                "Net Spec Position": "{:+,.0f}",
                "3W Momentum": "{:+,.0f}",
                "13W Change": "{:+,.0f}",
                "26W Change": "{:+,.0f}",
                "Net Spec % OI": "{:+.1f}%",
                "Signal Strength": "{:.1f}",
            }
        ),
        use_container_width=True,
        hide_index=True,
    )

    st.download_button(
        "⬇️ Download Scanner CSV",
        data=scanner_df.to_csv(index=False).encode("utf-8"),
        file_name="cftc_cot_market_scanner.csv",
        mime="text/csv",
    )


with detail_tab:
    st.subheader("📈 Market Deep Dive")

    labels = {}
    for _, row in snapshot.iterrows():
        code = row["cftc_contract_market_code"]
        labels[code] = (
            f"{row['market_and_exchange_names']} [{code}] — "
            f"{row['commodity_group_name']}"
        )

    ordered_codes = (
        [c for c in CORE_CODES if c in labels]
        + [c for c in labels if c not in CORE_CODES]
    )

    detail_search = st.text_input(
        "Filter Market List",
        placeholder="Type part of a market name",
        key="detail_search",
    )

    if detail_search.strip():
        q = detail_search.strip().lower()
        ordered_codes = [
            c for c in ordered_codes if q in labels[c].lower()
        ]

    if not ordered_codes:
        st.warning("No market matches the search.")
        st.stop()

    selected_code = st.selectbox(
        "Select Market",
        ordered_codes,
        format_func=lambda c: labels[c],
    )

    asset_df = (
        data[data["cftc_contract_market_code"] == selected_code]
        .sort_values("report_date_as_yyyy_mm_dd")
        .reset_index(drop=True)
    )

    lookback = st.slider(
        "Chart Lookback (Years)",
        min_value=1,
        max_value=5,
        value=3,
    )

    latest_asset_date = asset_df["report_date_as_yyyy_mm_dd"].max()
    cutoff = latest_asset_date - pd.DateOffset(years=lookback)
    chart_df = asset_df[
        asset_df["report_date_as_yyyy_mm_dd"] >= cutoff
    ].copy()

    latest = asset_df.iloc[-1]
    cot_idx = float(latest["COT_Index_Pct"])
    momentum = (
        0.0
        if pd.isna(latest["Net_NonComm_3W_Momentum"])
        else float(latest["Net_NonComm_3W_Momentum"])
    )
    wow = (
        0.0
        if pd.isna(latest["Net_NonComm_Change"])
        else float(latest["Net_NonComm_Change"])
    )

    st.caption(
        f"Latest observation: **{latest_asset_date:%Y-%m-%d}**"
    )

    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric("COT Index", f"{cot_idx:.1f}%")
    k2.metric(
        "Net Speculators",
        f"{int(latest['Net_NonComm']):+,}",
        f"{wow:+,.0f} WoW",
    )
    k3.metric("3W Momentum", f"{int(momentum):+,}")
    k4.metric(
        "Net Commercials",
        f"{int(latest['Net_Comm']):+,}",
    )
    k5.metric(
        "Net Spec % OI",
        f"{float(latest['Net_NonComm_Pct_OI']):+.1f}%",
    )

    detail_signal = snapshot[
        snapshot["cftc_contract_market_code"] == selected_code
    ].iloc[0]

    ds1, ds2, ds3 = st.columns(3)
    ds1.metric("Signal Strength", f"{float(detail_signal['Signal_Strength']):.0f}/100")
    ds2.metric("Priority", str(detail_signal["Priority"]))
    ds3.metric("Alert", str(detail_signal["Alert_Type"]))

    a1, a2 = st.columns(2)

    with a1:
        if cot_idx >= 90:
            st.error(f"🔥 EXTREME BULLISH CROWDING — {cot_idx:.1f}%")
        elif cot_idx <= 10:
            st.error(f"🧊 EXTREME BEARISH CROWDING — {cot_idx:.1f}%")
        elif cot_idx >= 70:
            st.success(f"📈 BULLISH positioning zone — {cot_idx:.1f}%")
        elif cot_idx <= 30:
            st.info(f"📉 BEARISH positioning zone — {cot_idx:.1f}%")
        else:
            st.write(f"⚖️ NEUTRAL positioning — {cot_idx:.1f}%")

    with a2:
        if cot_idx < 30 and momentum > 0:
            st.info("🔄 Positive momentum divergence.")
        elif cot_idx > 70 and momentum < 0:
            st.info("🔄 Negative momentum divergence.")
        elif momentum > 0:
            st.write("↗️ Speculative flow is increasing.")
        elif momentum < 0:
            st.write("↘️ Speculative flow is decreasing.")
        else:
            st.write("➡️ Speculative flow is broadly unchanged.")

    st.markdown("#### 1. Absolute Positioning & Open Interest")

    fig_abs = make_subplots(specs=[[{"secondary_y": True}]])
    for ycol, name, color, width, dash in [
        ("noncomm_positions_long_all", "Non-Comm Long", "#27ae60", 2, None),
        ("noncomm_positions_short_all", "Non-Comm Short", "#e74c3c", 2, None),
        ("comm_positions_long_all", "Commercial Long", "#2980b9", 1.5, "dot"),
        ("comm_positions_short_all", "Commercial Short", "#f39c12", 1.5, "dot"),
    ]:
        fig_abs.add_trace(
            go.Scatter(
                x=chart_df["report_date_as_yyyy_mm_dd"],
                y=chart_df[ycol],
                name=name,
                line=dict(color=color, width=width, dash=dash),
            )
        )

    fig_abs.add_trace(
        go.Scatter(
            x=chart_df["report_date_as_yyyy_mm_dd"],
            y=chart_df["open_interest_all"],
            name="Open Interest",
            line=dict(color="#95a5a6", width=1, dash="dash"),
        ),
        secondary_y=True,
    )
    fig_abs.update_layout(
        hovermode="x unified",
        margin=dict(l=40, r=40, t=15, b=20),
    )
    st.plotly_chart(fig_abs, use_container_width=True)

    st.markdown("#### 2. 3-Year COT Index / Positioning Regime")

    fig_idx = go.Figure()
    fig_idx.add_trace(
        go.Scatter(
            x=chart_df["report_date_as_yyyy_mm_dd"],
            y=chart_df["COT_Index_Pct"],
            name="COT Index",
            line=dict(color="#6c5ce7", width=2.5),
        )
    )
    fig_idx.add_hline(y=90, line_dash="dash", annotation_text="Extreme Bullish")
    fig_idx.add_hline(y=70, line_dash="dot", annotation_text="Bullish")
    fig_idx.add_hline(y=30, line_dash="dot", annotation_text="Bearish")
    fig_idx.add_hline(y=10, line_dash="dash", annotation_text="Extreme Bearish")
    fig_idx.update_yaxes(range=[0, 100], ticksuffix="%")
    fig_idx.update_layout(
        hovermode="x unified",
        margin=dict(l=40, r=40, t=15, b=20),
    )
    st.plotly_chart(fig_idx, use_container_width=True)

    st.markdown("#### 3. Speculator Flow Velocity")

    fig_flow = go.Figure()
    fig_flow.add_trace(
        go.Bar(
            x=chart_df["report_date_as_yyyy_mm_dd"],
            y=chart_df["Net_NonComm_Change"],
            name="1-Week Change",
        )
    )
    fig_flow.add_trace(
        go.Scatter(
            x=chart_df["report_date_as_yyyy_mm_dd"],
            y=chart_df["Net_NonComm_3W_Momentum"],
            name="3-Week Change",
            mode="lines",
        )
    )
    fig_flow.add_trace(
        go.Scatter(
            x=chart_df["report_date_as_yyyy_mm_dd"],
            y=chart_df["Net_NonComm_13W_Change"],
            name="13-Week Change",
            mode="lines",
        )
    )
    fig_flow.update_layout(
        hovermode="x unified",
        margin=dict(l=40, r=40, t=15, b=20),
    )
    st.plotly_chart(fig_flow, use_container_width=True)


with data_tab:
    st.subheader("📋 Data Explorer")

    data_group_options = ["All"] + sorted(
        data["commodity_group_name"]
        .dropna()
        .astype(str)
        .unique()
        .tolist()
    )
    explorer_group = st.selectbox(
        "Commodity Group",
        data_group_options,
        key="explorer_group",
    )

    explorer = data.copy()
    if explorer_group != "All":
        explorer = explorer[
            explorer["commodity_group_name"].astype(str) == explorer_group
        ]

    explorer = explorer.sort_values(
        "report_date_as_yyyy_mm_dd", ascending=False
    ).head(5000)

    explorer_cols = [
        "report_date_as_yyyy_mm_dd",
        "market_and_exchange_names",
        "commodity_group_name",
        "commodity_subgroup_name",
        "open_interest_all",
        "noncomm_positions_long_all",
        "noncomm_positions_short_all",
        "Net_NonComm",
        "Net_NonComm_Change",
        "Net_NonComm_3W_Momentum",
        "Net_NonComm_13W_Change",
        "Net_NonComm_26W_Change",
        "Net_Comm",
        "Net_NonComm_Pct_OI",
        "COT_Index_Pct",
        "COT_Index_WoW_Change",
        "Positioning_State",
    ]

    explorer_table = explorer[explorer_cols].rename(
        columns={
            "report_date_as_yyyy_mm_dd": "Report Date",
            "market_and_exchange_names": "Market",
            "commodity_group_name": "Group",
            "commodity_subgroup_name": "Subgroup",
            "open_interest_all": "Open Interest",
            "noncomm_positions_long_all": "Non-Comm Long",
            "noncomm_positions_short_all": "Non-Comm Short",
            "Net_NonComm": "Net Spec",
            "Net_NonComm_Change": "WoW Change",
            "Net_NonComm_3W_Momentum": "3W Change",
            "Net_NonComm_13W_Change": "13W Change",
            "Net_NonComm_26W_Change": "26W Change",
            "Net_Comm": "Net Commercial",
            "Net_NonComm_Pct_OI": "Net Spec % OI",
            "COT_Index_Pct": "COT Index %",
            "COT_Index_WoW_Change": "COT Index WoW",
            "Positioning_State": "Positioning State",
        }
    )

    st.dataframe(
        explorer_table.style.format(
            {
                "Open Interest": "{:,.0f}",
                "Non-Comm Long": "{:,.0f}",
                "Non-Comm Short": "{:,.0f}",
                "Net Spec": "{:+,.0f}",
                "WoW Change": "{:+,.0f}",
                "3W Change": "{:+,.0f}",
                "13W Change": "{:+,.0f}",
                "26W Change": "{:+,.0f}",
                "Net Commercial": "{:+,.0f}",
                "Net Spec % OI": "{:+.1f}%",
                "COT Index %": "{:.1f}%",
                "COT Index WoW": "{:+.1f}%",
            }
        ),
        use_container_width=True,
        hide_index=True,
    )

    st.download_button(
        "⬇️ Download Historical COT CSV",
        data=explorer.to_csv(index=False).encode("utf-8"),
        file_name="cftc_legacy_futures_only_history.csv",
        mime="text/csv",
    )


st.divider()
st.caption(
    "Source: U.S. Commodity Futures Trading Commission (CFTC), "
    "Legacy Futures Only Commitments of Traders dataset. "
    "Reports are normally released Fridays at 3:30 p.m. Eastern Time "
    "and reflect positions as of the preceding Tuesday."
)
