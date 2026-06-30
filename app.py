"""Streamlit web UI for the reconciliation assistant (bonus).

This is a thin presentation layer: it reuses the SAME rule engine
(reconcile.reconcile) as the CLI. No matching logic lives here.

Run with:
    streamlit run app.py
"""

from __future__ import annotations

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

import pandas as pd
import streamlit as st

from data_ingestion import load_all
from reconcile import reconcile

STATUS_COLORS = {
    "Matched": "#1a7f37",        # green
    "Partial Match": "#9a6700",  # amber
    "Suspicious": "#cf222e",     # red
    "Needs Review": "#bc4c00",   # orange
    "Unmatched": "#57606a",      # gray
}


@st.cache_data
def get_results(use_llm: bool) -> list[dict]:
    invoices, payments, notes = load_all()
    return reconcile(invoices, payments, notes, use_llm=use_llm)


def to_dataframe(results: list[dict]) -> pd.DataFrame:
    rows = []
    for r in results:
        rows.append(
            {
                "Invoice": r["invoice_id"] or "—",
                "Payment(s)": ", ".join(r["matched_payment_ids"]) or "—",
                "Status": r["status"],
                "Confidence": r["confidence"],
                "Remaining": r["remaining_balance"] if r["remaining_balance"] else 0.0,
                "Suggested action": r["suggested_action"],
            }
        )
    return pd.DataFrame(rows)


def main() -> None:
    st.set_page_config(page_title="Reconciliation Assistant", page_icon="💳", layout="wide")
    st.title("💳 Invoice / Payment Reconciliation Assistant")
    st.caption(
        "Rule-based matching · AI only writes the explanations · "
        "decisions are never made by the LLM."
    )

    # --- sidebar controls ---
    with st.sidebar:
        st.header("Controls")
        use_llm = st.checkbox(
            "Use Claude for explanations", value=False,
            help="Falls back to deterministic templates if no API key is set.",
        )
        results = get_results(use_llm)
        all_statuses = sorted({r["status"] for r in results})
        chosen = st.multiselect("Filter by status", all_statuses, default=all_statuses)
        search = st.text_input("Search (invoice or payment id)", "").strip().upper()

    # --- summary metrics ---
    counts = {s: 0 for s in STATUS_COLORS}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    cols = st.columns(len(STATUS_COLORS))
    for col, (status, color) in zip(cols, STATUS_COLORS.items()):
        col.markdown(
            f"<div style='text-align:center'>"
            f"<div style='font-size:1.8rem;font-weight:700;color:{color}'>{counts[status]}</div>"
            f"<div style='color:{color}'>{status}</div></div>",
            unsafe_allow_html=True,
        )
    st.divider()

    # --- filtered results ---
    filtered = [
        r for r in results
        if r["status"] in chosen
        and (not search
             or search in (r["invoice_id"] or "")
             or any(search in p for p in r["matched_payment_ids"]))
    ]

    df = to_dataframe(filtered)

    def color_status(val):
        return f"color: {STATUS_COLORS.get(val, '#000')}; font-weight: 600"

    st.subheader(f"Results ({len(filtered)})")
    st.dataframe(
        df.style.map(color_status, subset=["Status"]).format(
            {"Confidence": "{:.2f}", "Remaining": "{:,.2f}"}
        ),
        use_container_width=True,
        hide_index=True,
    )

    # --- detail / explanation per row ---
    st.subheader("Details & explanations")
    for r in filtered:
        label = r["invoice_id"] or f"(orphan) {', '.join(r['matched_payment_ids'])}"
        color = STATUS_COLORS.get(r["status"], "#000")
        with st.expander(f"{label}  ·  {r['status']}  ·  confidence {r['confidence']:.2f}"):
            st.markdown(
                f"**Status:** <span style='color:{color};font-weight:600'>{r['status']}</span>  \n"
                f"**Payments:** {', '.join(r['matched_payment_ids']) or '—'}  \n"
                f"**Remaining balance:** "
                f"{r['remaining_balance'] if r['remaining_balance'] is not None else '—'}  \n"
                f"**Suggested action:** {r['suggested_action']}",
                unsafe_allow_html=True,
            )
            st.info(r["explanation"])

    # --- raw JSON download ---
    import json

    st.download_button(
        "⬇️ Download output.json",
        data=json.dumps(results, indent=2, ensure_ascii=False),
        file_name="output.json",
        mime="application/json",
    )


if __name__ == "__main__":
    main()
