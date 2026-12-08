import json
import os
from datetime import date

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from cot_data import (
    CORE_CODES,
    DATA_DIR,
    MARKET_CODE,
    MARKET_NAME,
    REPORT_DATE,
    attach_tuesday_spot_prices,
    clean_market_code,
    download_changed_archives,
    get_spot_ticker_map,
    load_alert_config,
    load_history,
    make_excel,
    save_alert_config,
    send_email_alert,
)

st.set_page_config(
    layout="wide",
    page_title="Institutional Macro COT Engine",
    page_icon="🎯",
)

st.title("🎯 Institutional Macro Trend & COT Positioning Engine")
st.caption(
    "Persistent CFTC Legacy Futures Only storage (up to 10 years) • "
    "Manual & Friday 19:00 ET refresh • Yahoo Finance Tuesday spot prices • "
    "Positioning scanner & email alerts"
)

MAX_HISTORY_YEARS = 10
ROLLING_WEEKS = 156

NUMERIC_MAP = {
    "Open_Interest_All": "open_interest_all",
    "NonComm_Positions_Long_All": "noncomm_positions_long_all",
    "NonComm_Positions_Short_All": "noncomm_positions_short_all",
    "Comm_Positions_Long_All": "comm_positions_long_all",
    "Comm_Positions_Short_All": "comm_positions_short_all",
}


def prepare_data(raw_df: pd.DataFrame) -> pd.DataFrame:
    if raw_df is None or raw_df.empty:
        return pd.DataFrame()

    df = raw_df.copy()
    rename_cols = {
        MARKET_CODE: "cftc_contract_market_code",
        MARKET_NAME: "market_and_exchange_names",
        REPORT_DATE: "report_date_as_yyyy_mm_dd",
    }
    for src, dst in NUMERIC_MAP.items():
        if src in df.columns:
            rename_cols[src] = dst

    df = df.rename(columns=rename_cols)
    df["cftc_contract_market_code"] = clean_market_code(df["cftc_contract_market_code"])
    df["report_date_as_yyyy_mm_dd"] = pd.to_datetime(
        df["report_date_as_yyyy_mm_dd"], errors="coerce"
    )

    for fallback_col in ["contract_market_name", "commodity", "commodity_subgroup_name", "commodity_group_name"]:
        if fallback_col not in df.columns:
            df[fallback_col] = "Uncategorized"
        else:
            df[fallback_col] = df[fallback_col].fillna("Uncategorized").astype(str)

    num_cols = list(NUMERIC_MAP.values())
    for col in num_cols:
        if col not in df.columns:
            df[col] = 0.0
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df = df.dropna(
        subset=["cftc_contract_market_code", "report_date_as_yyyy_mm_dd", *num_cols]
    )

    cutoff = pd.Timestamp.now() - pd.DateOffset(years=MAX_HISTORY_YEARS)
    df = df[df["report_date_as_yyyy_mm_dd"] >= cutoff]

    df = (
        df.sort_values(["cftc_contract_market_code", "report_date_as_yyyy_mm_dd"])
        .drop_duplicates(["cftc_contract_market_code", "report_date_as_yyyy_mm_dd"], keep="last")
        .reset_index(drop=True)
    )

    df["Net_NonComm"] = df["noncomm_positions_long_all"] - df["noncomm_positions_short_all"]
    df["Net_Comm"] = df["comm_positions_long_all"] - df["comm_positions_short_all"]

    grouped = df.groupby("cftc_contract_market_code")["Net_NonComm"]
    df["Net_NonComm_Change"] = grouped.diff(1)
    df["Net_NonComm_3W_Momentum"] = grouped.diff(3)
    df["Net_NonComm_13W_Change"] = grouped.diff(13)
    df["Net_NonComm_26W_Change"] = grouped.diff(26)

    oi = df["open_interest_all"].replace(0, pd.NA)
    df["Net_NonComm_Pct_OI"] = (df["Net_NonComm"] / oi) * 100
    df["NonComm_Long_Pct"] = (df["noncomm_positions_long_all"] / oi) * 100
    df["NonComm_Short_Pct"] = (df["noncomm_positions_short_all"] / oi) * 100
    df["Comm_Long_Pct"] = (df["comm_positions_long_all"] / oi) * 100
    df["Comm_Short_Pct"] = (df["comm_positions_short_all"] / oi) * 100

    rolling_min = grouped.transform(lambda x: x.rolling(ROLLING_WEEKS, min_periods=10).min())
    rolling_max = grouped.transform(lambda x: x.rolling(ROLLING_WEEKS, min_periods=10).max())

    df["3Y_Min_Net_NonComm"] = rolling_min
    df["3Y_Max_Net_NonComm"] = rolling_max

    width = (rolling_max - rolling_min).replace(0, pd.NA)
    df["COT_Index_Pct"] = ((df["Net_NonComm"] - rolling_min) / width) * 100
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


@st.cache_data(ttl=3600, show_spinner=False)
def load_prepared_history(cache_bust: int = 0) -> pd.DataFrame:
    raw = load_history(full_columns=False, years=MAX_HISTORY_YEARS)
    prepared = prepare_data(raw)
    if prepared.empty:
        return prepared
    return attach_tuesday_spot_prices(prepared, codes=CORE_CODES)


def build_alert_snapshot(history: pd.DataFrame) -> pd.DataFrame:
    ordered = history.sort_values(
        ["cftc_contract_market_code", "report_date_as_yyyy_mm_dd"]
    ).copy()

    g = ordered.groupby("cftc_contract_market_code")
    ordered["Prev_COT_Index_Pct"] = g["COT_Index_Pct"].shift(1)
    ordered["Fresh_COT_Move"] = ordered["COT_Index_Pct"] - ordered["Prev_COT_Index_Pct"]

    current = ordered.groupby("cftc_contract_market_code").tail(1).copy()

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

    weekly_change = ordered["Net_NonComm_Change"]
    rolling_flow_std = weekly_change.groupby(
        ordered["cftc_contract_market_code"]
    ).transform(lambda x: x.rolling(52, min_periods=12).std())
    ordered["Flow_Std_52W"] = rolling_flow_std

    latest_flow_std = ordered.groupby("cftc_contract_market_code").tail(1)[
        ["cftc_contract_market_code", "Flow_Std_52W"]
    ]
    current = current.merge(
        latest_flow_std, on="cftc_contract_market_code", how="left", suffixes=("", "_latest")
    )

    current["Flow_Z"] = (
        current["Net_NonComm_3W_Momentum"] / current["Flow_Std_52W"].replace(0, pd.NA)
    ).replace([float("inf"), float("-inf")], pd.NA)
    current["Flow_Abs_PctRank"] = current["Flow_Z"].abs().rank(pct=True).fillna(0) * 100

    current["Extreme_Score"] = ((current["COT_Index_Pct"] - 50).abs() / 50 * 40).clip(0, 40)
    current["Reversal_Score"] = (current["Fresh_COT_Move"].abs().fillna(0) * 3).clip(0, 30)
    current.loc[
        ~(current["Fresh_Bullish_Reversal"] | current["Fresh_Bearish_Reversal"]),
        "Reversal_Score",
    ] *= 0.35
    current["Flow_Score"] = (current["Flow_Abs_PctRank"] / 100 * 20).clip(0, 20)

    current["Persistence_Score"] = 0.0
    current.loc[
        (current["COT_Index_Pct"] >= 70) & (current["Net_NonComm_13W_Change"] > 0),
        "Persistence_Score",
    ] = 10
    current.loc[
        (current["COT_Index_Pct"] <= 30) & (current["Net_NonComm_13W_Change"] < 0),
        "Persistence_Score",
    ] = 10

    current["Signal_Strength"] = (
        current["Extreme_Score"]
        + current["Reversal_Score"]
        + current["Flow_Score"]
        + current["Persistence_Score"]
    ).clip(0, 100)

    current["Bias"] = "Neutral"
    current.loc[current["COT_Index_Pct"] >= 70, "Bias"] = "Bullish"
    current.loc[current["COT_Index_Pct"] <= 30, "Bias"] = "Bearish"

    current["Alert_Type"] = "Monitor"
    current.loc[current["COT_Index_Pct"] >= 90, "Alert_Type"] = "🔥 Extreme Bullish"
    current.loc[current["COT_Index_Pct"] <= 10, "Alert_Type"] = "🧊 Extreme Bearish"
    current.loc[current["Emerging_Bullish_Reversal"], "Alert_Type"] = "↗️ Emerging Bullish Reversal"
    current.loc[current["Emerging_Bearish_Reversal"], "Alert_Type"] = "↘️ Emerging Bearish Reversal"
    current.loc[current["Fresh_Bullish_Reversal"], "Alert_Type"] = "🚨 Fresh Bullish Reversal"
    current.loc[current["Fresh_Bearish_Reversal"], "Alert_Type"] = "🚨 Fresh Bearish Reversal"

    current["Priority"] = pd.cut(
        current["Signal_Strength"],
        bins=[-0.01, 25, 50, 70, 85, 100.01],
        labels=["Low", "Watch", "Actionable", "High", "Critical"],
    )
    return current


if "cache_bust" not in st.session_state:
    st.session_state.cache_bust = 0

with st.sidebar:
    st.header("⚙️ Controls & Storage")
    st.caption(f"Persistent volume: `{DATA_DIR}` (up to {MAX_HISTORY_YEARS} years)")

    if st.button("🔄 Manual CFTC Refresh Now", use_container_width=True):
        with st.spinner("Checking CFTC archives & refreshing cache..."):
            updated = download_changed_archives(years=MAX_HISTORY_YEARS)
            st.session_state.cache_bust += 1
            load_prepared_history.clear()
        st.success(f"Refresh complete. Updated years: {updated or 'none (up to date)'}")
        st.rerun()

    status_path = DATA_DIR / "updater_status.json"
    if status_path.exists():
        try:
            st_info = json.loads(status_path.read_text(encoding="utf-8"))
            st.caption(
                f"Auto-updater: `{st_info.get('result', 'unknown')}` • "
                f"Last check: `{st_info.get('checked_at_eastern', 'n/a')}`"
            )
        except Exception:
            pass

    st.divider()
    st.subheader("📧 Email Alert Configuration")
    cfg = load_alert_config()
    alert_enabled = st.checkbox("Enable Email Alerts", value=bool(cfg.get("enabled", False)))
    smtp_host = st.text_input("SMTP Host", value=cfg.get("smtp_host", ""))
    smtp_port = st.number_input("SMTP Port", min_value=1, max_value=65535, value=int(cfg.get("smtp_port", 587)))
    smtp_user = st.text_input("SMTP Username", value=cfg.get("smtp_user", ""))
    smtp_password = st.text_input("SMTP Password", value=cfg.get("smtp_password", ""), type="password")
    email_from = st.text_input("From Address", value=cfg.get("email_from", ""))
    email_to = st.text_input("To Address(es)", value=cfg.get("email_to", ""), placeholder="you@example.com")
    use_tls = st.checkbox("Use STARTTLS", value=bool(cfg.get("use_tls", True)))
    min_strength = st.slider("Min Signal Strength", min_value=0, max_value=100, value=int(cfg.get("min_signal_strength", 70)))

    new_cfg = {
        "enabled": alert_enabled,
        "smtp_host": smtp_host.strip(),
        "smtp_port": int(smtp_port),
        "smtp_user": smtp_user.strip(),
        "smtp_password": smtp_password,
        "email_from": email_from.strip(),
        "email_to": email_to.strip(),
        "use_tls": use_tls,
        "min_signal_strength": float(min_strength),
        "only_fresh_reversals": bool(cfg.get("only_fresh_reversals", False)),
    }

    b1, b2 = st.columns(2)
    with b1:
        if st.button("💾 Save", use_container_width=True):
            save_alert_config(new_cfg)
            st.success("Saved alert config.")
    with b2:
        if st.button("✉️ Test", use_container_width=True):
            save_alert_config(new_cfg)
            ok, msg = send_email_alert(
                subject="[CoT-Watcher] Test Alert",
                body="This is a test email alert from CoT-Watcher.",
                config=new_cfg,
            )
            (st.success if ok else st.error)(msg)


data = load_prepared_history(st.session_state.cache_bust)
if data.empty:
    st.warning(
        "No COT data loaded yet. Click **Manual CFTC Refresh Now** in the sidebar "
        "or start the `cot-updater` service to populate persistent storage."
    )
    st.stop()

snapshot = build_alert_snapshot(data)

# =============================================================================
# EXCEL EXPORT (LATEST WEEK BY DEFAULT, OR UP TO 10-YEAR DATE RANGE)
# =============================================================================
with st.expander("📥 Excel Export (Grouped by CFTC Code, Newest Date First)", expanded=False):
    ex_col1, ex_col2, ex_col3 = st.columns([2, 2, 2])
    with ex_col1:
        export_mode = st.radio(
            "Export Scope",
            ["Latest Week (Default)", "10-Year Date Range"],
            index=0,
        )
    min_avail_date = data["report_date_as_yyyy_mm_dd"].min().date()
    max_avail_date = data["report_date_as_yyyy_mm_dd"].max().date()

    with ex_col2:
        start_export = st.date_input(
            "Start Date",
            value=max(min_avail_date, date(max_avail_date.year - 1, max_avail_date.month, max_avail_date.day)),
            min_value=min_avail_date,
            max_value=max_avail_date,
            disabled=(export_mode == "Latest Week (Default)"),
        )
    with ex_col3:
        end_export = st.date_input(
            "End Date",
            value=max_avail_date,
            min_value=min_avail_date,
            max_value=max_avail_date,
            disabled=(export_mode == "Latest Week (Default)"),
        )

    try:
        excel_bytes = make_excel(
            history_df=data,
            codes=None,
            start=start_export,
            end=end_export,
            latest_week_only=(export_mode == "Latest Week (Default)"),
        )
        filename = (
            f"cot_latest_week_{max_avail_date:%Y%m%d}.xlsx"
            if export_mode == "Latest Week (Default)"
            else f"cot_history_{start_export:%Y%m%d}_{end_export:%Y%m%d}.xlsx"
        )
        st.download_button(
            "⬇️ Download Excel (.xlsx)",
            data=excel_bytes,
            file_name=filename,
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    except Exception as exc:
        st.error(f"Excel export error: {exc}")


# =============================================================================
# PRIORITY ALERTS
# =============================================================================
st.subheader("🚨 Weekly Institutional Positioning Alerts")
priority_alerts = snapshot[
    (snapshot["Signal_Strength"] >= 50)
    | snapshot["Fresh_Bullish_Reversal"]
    | snapshot["Fresh_Bearish_Reversal"]
].copy().sort_values(["Signal_Strength", "COT_Index_Pct"], ascending=[False, False])

if priority_alerts.empty:
    st.info("No high-priority positioning alerts in the latest CFTC report.")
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
            spot_val = row.get("Tuesday_Spot_Price")
            spot_txt = f" • Spot **{float(spot_val):,.2f}**" if pd.notna(spot_val) else ""
            card_fn = st.error if score >= 85 else (st.warning if score >= 70 else st.info)
            card_fn(
                f"**{title}**\n\n{signal}\n\n"
                f"Score **{score:.0f}/100** • COT **{cot_value:.1f}%** • 3W **{flow_txt}**{spot_txt}"
            )


scanner_tab, detail_tab, data_tab = st.tabs(
    ["🔎 Market Scanner", "📈 Market Deep Dive", "📋 Data Explorer"]
)

with scanner_tab:
    st.subheader("🔎 Institutional COT Market Scanner")
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        group_options = ["All"] + sorted(snapshot["commodity_group_name"].unique().tolist())
        selected_group = st.selectbox("Commodity Group", group_options)
    with c2:
        search_text = st.text_input("Market Search", placeholder="Gold, Crude, S&P, Euro...")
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
        filtered = filtered[filtered["commodity_group_name"] == selected_group]
    if search_text.strip():
        q = search_text.strip().lower()
        haystack = (
            filtered["market_and_exchange_names"].fillna("").astype(str)
            + " "
            + filtered["cftc_contract_market_code"].fillna("").astype(str)
            + " "
            + filtered["commodity"].fillna("").astype(str)
        ).str.lower()
        filtered = filtered[haystack.str.contains(q, na=False)]

    if signal_filter == "Extreme Only":
        filtered = filtered[(filtered["COT_Index_Pct"] <= 10) | (filtered["COT_Index_Pct"] >= 90)]
    elif signal_filter == "Divergences Only":
        filtered = filtered[
            ((filtered["COT_Index_Pct"] <= 30) & (filtered["Net_NonComm_3W_Momentum"] > 0))
            | ((filtered["COT_Index_Pct"] >= 70) & (filtered["Net_NonComm_3W_Momentum"] < 0))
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
    filtered = filtered.sort_values(rank_map[rank_choice], ascending=False)

    scanner_cols = [
        "cftc_contract_market_code",
        "market_and_exchange_names",
        "Spot_Ticker",
        "Tuesday_Spot_Price",
        "COT_Index_Pct",
        "Net_NonComm",
        "Net_NonComm_3W_Momentum",
        "Net_NonComm_13W_Change",
        "Net_NonComm_26W_Change",
        "Signal_Strength",
        "Priority",
        "Bias",
        "Alert_Type",
    ]
    scanner_df = filtered[scanner_cols].rename(
        columns={
            "cftc_contract_market_code": "CFTC Code",
            "market_and_exchange_names": "Market",
            "Spot_Ticker": "Spot Ticker",
            "Tuesday_Spot_Price": "Tuesday Spot",
            "COT_Index_Pct": "COT Index %",
            "Net_NonComm": "Net Spec Position",
            "Net_NonComm_3W_Momentum": "3W Momentum",
            "Net_NonComm_13W_Change": "13W Change",
            "Net_NonComm_26W_Change": "26W Change",
            "Signal_Strength": "Signal Strength",
        }
    )

    st.dataframe(
        scanner_df.style.format(
            {
                "Tuesday Spot": "{:,.4f}",
                "COT Index %": "{:.1f}%",
                "Net Spec Position": "{:+,.0f}",
                "3W Momentum": "{:+,.0f}",
                "13W Change": "{:+,.0f}",
                "26W Change": "{:+,.0f}",
                "Signal Strength": "{:.1f}",
            },
            na_rep="—",
        ),
        use_container_width=True,
        hide_index=True,
    )

with detail_tab:
    st.subheader("📈 Market Deep Dive")
    labels = {
        row["cftc_contract_market_code"]: (
            f"{row['market_and_exchange_names']} [{row['cftc_contract_market_code']}]"
        )
        for _, row in snapshot.iterrows()
    }
    ordered_codes = [c for c in CORE_CODES if c in labels] + [c for c in labels if c not in CORE_CODES]

    selected_code = st.selectbox("Select Market", ordered_codes, format_func=lambda c: labels[c])
    asset_df = (
        data[data["cftc_contract_market_code"] == selected_code]
        .sort_values("report_date_as_yyyy_mm_dd")
        .reset_index(drop=True)
    )

    lookback = st.slider("Chart Lookback (Years)", min_value=1, max_value=MAX_HISTORY_YEARS, value=3)
    latest_asset_date = asset_df["report_date_as_yyyy_mm_dd"].max()
    cutoff = latest_asset_date - pd.DateOffset(years=lookback)
    chart_df = asset_df[asset_df["report_date_as_yyyy_mm_dd"] >= cutoff].copy()

    latest = asset_df.iloc[-1]
    spot_val = latest.get("Tuesday_Spot_Price")
    spot_ticker = latest.get("Spot_Ticker") or get_spot_ticker_map().get(selected_code, "N/A")

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("COT Index", f"{float(latest['COT_Index_Pct']):.1f}%")
    k2.metric("Net Speculators", f"{int(latest['Net_NonComm']):+,}")
    k3.metric(
        f"Tuesday Spot ({spot_ticker})",
        f"{float(spot_val):,.4f}" if pd.notna(spot_val) else "—",
    )
    k4.metric("Latest Report", f"{latest_asset_date:%Y-%m-%d}")

    fig_abs = make_subplots(specs=[[{"secondary_y": True}]])
    fig_abs.add_trace(
        go.Scatter(
            x=chart_df["report_date_as_yyyy_mm_dd"],
            y=chart_df["Net_NonComm"],
            name="Net Non-Comm",
            line=dict(color="#2980b9", width=2),
        ),
        secondary_y=False,
    )
    if "Tuesday_Spot_Price" in chart_df.columns and chart_df["Tuesday_Spot_Price"].notna().any():
        fig_abs.add_trace(
            go.Scatter(
                x=chart_df["report_date_as_yyyy_mm_dd"],
                y=chart_df["Tuesday_Spot_Price"],
                name=f"Tuesday Spot ({spot_ticker})",
                line=dict(color="#e67e22", width=2, dash="dot"),
            ),
            secondary_y=True,
        )
    fig_abs.update_layout(hovermode="x unified", margin=dict(l=40, r=40, t=20, b=20))
    st.plotly_chart(fig_abs, use_container_width=True)

    fig_idx = go.Figure()
    fig_idx.add_trace(
        go.Scatter(
            x=chart_df["report_date_as_yyyy_mm_dd"],
            y=chart_df["COT_Index_Pct"],
            name="COT Index",
            line=dict(color="#6c5ce7", width=2.5),
        )
    )
    fig_idx.update_yaxes(range=[0, 100], ticksuffix="%")
    fig_idx.update_layout(hovermode="x unified", margin=dict(l=40, r=40, t=20, b=20))
    st.plotly_chart(fig_idx, use_container_width=True)

with data_tab:
    st.subheader("📋 Data Explorer (Up to 10 Years)")
    explorer = data.sort_values(
        ["cftc_contract_market_code", "report_date_as_yyyy_mm_dd"],
        ascending=[True, False],
    ).head(5000)
    st.dataframe(explorer, use_container_width=True, hide_index=True)
