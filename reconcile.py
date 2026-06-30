"""Reconciliation engine: turns raw data into per-invoice decisions.

Pipeline:
  1. MATCH    -- reference/PO first (strong, unique), vendor-name fuzzy fallback.
  2. CLASSIFY -- compare amount + currency -> one of 5 statuses + confidence.
  3. ORPHANS  -- payments nobody used: try to recover by amount against open
                 balances (suggestion only), else flag for investigation.

All financial decisions are rule-based here. The LLM (explain.py) only writes
the human-readable sentence afterwards.
"""

from __future__ import annotations

from explain import explain
from matching import reference_match, vendor_similarity
from notes import interpret_notes

# --- tunables (kept explicit so they can be defended in review) --------------
VENDOR_NAME_THRESHOLD = 85   # fuzzy score to accept a name-only fallback match
DISCOUNT_PCT = 0.05          # shortfall <= 5% of invoice -> treat as discount
AMOUNT_TOLERANCE = 0.01      # cents tolerance for "equal" amounts

STATUSES = ("Matched", "Partial Match", "Needs Review", "Unmatched", "Suspicious")

ACTIONS = {
    "Matched": "Auto-match - no action needed",
    "Partial Match": "Keep invoice open - await remaining balance",
    "Suspicious": "Manual review - possible duplicate payment",
    "Needs Review": "Manual review required",
    "unmatched_invoice": "Follow up - invoice unpaid",
    "orphan_payment": "Investigate - payment with no matching invoice",
}


# --- confidence ---------------------------------------------------------------
def _confidence(match_type, amount_state, currency_match, vendor_sim) -> float:
    """Transparent additive score from independent signals (0..0.98)."""
    score = {"invoice_id": 0.50, "po_number": 0.50, "vendor": 0.25}.get(match_type, 0.0)
    score += {
        "exact": 0.30, "discount": 0.20, "partial": 0.20, "over": 0.10,
    }.get(amount_state, 0.0)
    score += 0.08 if currency_match else -0.15
    if vendor_sim >= 85:
        score += 0.07
    elif vendor_sim >= 60:
        score += 0.04
    return max(0.0, min(score, 0.98))


# --- matching -----------------------------------------------------------------
def _match_payments(invoices, payments):
    """invoice_id -> list of {payment, match_type, vendor_sim}. Tracks used ids."""
    matches = {inv["invoice_id"]: [] for inv in invoices}
    used: set[str] = set()

    # Pass 1: explicit reference / PO (strong, unique).
    for inv in invoices:
        for pay in payments:
            mtype = reference_match(inv, pay)
            if mtype:
                matches[inv["invoice_id"]].append(
                    {
                        "payment": pay,
                        "match_type": mtype,
                        "vendor_sim": vendor_similarity(inv["vendor"], pay["payer_name"]),
                    }
                )
                used.add(pay["payment_id"])

    # Pass 2: vendor-name fuzzy fallback, only for invoices still unmatched and
    # only over payments not already consumed (avoids stealing a referenced pay).
    for inv in invoices:
        if matches[inv["invoice_id"]]:
            continue
        best, best_score = None, 0.0
        for pay in payments:
            if pay["payment_id"] in used:
                continue
            sim = vendor_similarity(inv["vendor"], pay["payer_name"])
            if sim > best_score:
                best, best_score = pay, sim
        if best and best_score >= VENDOR_NAME_THRESHOLD:
            matches[inv["invoice_id"]].append(
                {"payment": best, "match_type": "vendor", "vendor_sim": best_score}
            )
            used.add(best["payment_id"])

    return matches, used


# --- classification of a single invoice --------------------------------------
def _amounts_equal(a, b) -> bool:
    return abs(a - b) <= AMOUNT_TOLERANCE


def _classify(inv, matched, flags, note_texts):
    inv_amount = inv["amount"]
    inv_ccy = inv["currency"]

    ctx = {
        "invoice_id": inv["invoice_id"],
        "vendor": inv["vendor"],
        "inv_amount": inv_amount,
        "inv_currency": inv_ccy,
        "po_number": inv["po_number"],
        "note_texts": note_texts,
        "payment_ids": [m["payment"]["payment_id"] for m in matched],
    }

    # No payment at all -> invoice-side Unmatched.
    if not matched:
        ctx.update(status="Unmatched", remaining=inv_amount)
        return _result(ctx, confidence=0.0, action=ACTIONS["unmatched_invoice"])

    primary = matched[0]
    pay = primary["payment"]
    ctx.update(
        payer_name=pay["payer_name"],
        pay_currency=pay["currency"],
        paid_amount=pay["amount"],
        match_type=primary["match_type"],
        vendor_sim=primary["vendor_sim"],
    )

    # Duplicate: 2+ payments, each (roughly) covering the invoice on its own.
    if len(matched) >= 2:
        each_covers = all(_amounts_equal(m["payment"]["amount"], inv_amount) for m in matched)
        if each_covers or "duplicate" in flags:
            ctx.update(status="Suspicious", amount_state="exact", remaining=0.0)
            conf = min(_confidence(primary["match_type"], "exact", True, primary["vendor_sim"]), 0.80)
            return _result(ctx, confidence=conf, action=ACTIONS["Suspicious"])

    currency_match = pay["currency"] == inv_ccy

    # Currency mismatch -> never auto-match across currencies (no FX here).
    if not currency_match:
        ctx.update(status="Needs Review", reason="currency_mismatch", remaining=None,
                   amount_state="exact" if _amounts_equal(pay["amount"], inv_amount) else "partial")
        conf = min(_confidence(primary["match_type"], "exact", False, primary["vendor_sim"]), 0.60)
        return _result(ctx, confidence=conf, action=ACTIONS["Needs Review"])

    paid = sum(m["payment"]["amount"] for m in matched)
    shortfall = round(inv_amount - paid, 2)

    if _amounts_equal(paid, inv_amount):
        ctx.update(status="Matched", amount_state="exact", remaining=0.0)
        conf = _confidence(primary["match_type"], "exact", True, primary["vendor_sim"])
        return _result(ctx, confidence=conf, action=ACTIONS["Matched"])

    if shortfall > 0:
        is_discount = shortfall <= inv_amount * DISCOUNT_PCT or "discount" in flags
        if is_discount and "partial" not in flags:
            ctx.update(status="Matched", amount_state="discount", remaining=0.0,
                       discount=shortfall)
            conf = _confidence(primary["match_type"], "discount", True, primary["vendor_sim"])
            return _result(ctx, confidence=conf, action=ACTIONS["Matched"])
        ctx.update(status="Partial Match", amount_state="partial", remaining=shortfall)
        conf = _confidence(primary["match_type"], "partial", True, primary["vendor_sim"])
        return _result(ctx, confidence=conf, action=ACTIONS["Partial Match"])

    # Overpayment.
    ctx.update(status="Needs Review", reason="overpayment", remaining=0.0,
               amount_state="over")
    conf = min(_confidence(primary["match_type"], "over", True, primary["vendor_sim"]), 0.60)
    return _result(ctx, confidence=conf, action=ACTIONS["Needs Review"])


# --- orphan payments ----------------------------------------------------------
def _orphan_result(pay, open_invoices):
    """A payment nobody referenced. Try to recover by amount; else investigate."""
    candidates = [
        inv for inv, bal in open_invoices
        if inv["currency"] == pay["currency"] and abs(bal - pay["amount"]) <= AMOUNT_TOLERANCE
    ]
    ctx = {
        "invoice_id": None,
        "payment_ids": [pay["payment_id"]],
        "payer_name": pay["payer_name"],
        "paid_amount": pay["amount"],
        "pay_currency": pay["currency"],
        "inv_currency": pay["currency"],
        "inv_amount": None,
        "orphan": True,
        "note_texts": [],
    }

    if len(candidates) == 1:
        inv = candidates[0]
        ctx.update(invoice_id=inv["invoice_id"], status="Needs Review",
                   reason="amount_suggestion", remaining=None)
        return _result(ctx, confidence=0.40, action=ACTIONS["Needs Review"])

    # 0 candidates, or ambiguous (>1) -> do not guess.
    ctx.update(status="Unmatched", remaining=None)
    return _result(ctx, confidence=0.0, action=ACTIONS["orphan_payment"])


# --- assembly -----------------------------------------------------------------
def _result(ctx, confidence, action):
    ctx = dict(ctx)
    ctx["confidence"] = round(confidence, 2)
    ctx["suggested_action"] = action
    return ctx


def _to_output(ctx, use_llm):
    """Project the rich internal ctx down to the required output fields."""
    return {
        "invoice_id": ctx["invoice_id"],
        "matched_payment_ids": ctx.get("payment_ids", []),
        "status": ctx["status"],
        "confidence": ctx["confidence"],
        "remaining_balance": ctx.get("remaining"),
        "suggested_action": ctx["suggested_action"],
        "explanation": explain(ctx, use_llm=use_llm),
    }


def reconcile(invoices, payments, notes, use_llm: bool = False) -> list[dict]:
    note_index = interpret_notes(notes, invoices, use_llm=use_llm)
    matches, used = _match_payments(invoices, payments)

    internal: list[dict] = []
    for inv in invoices:
        entry = note_index.get(inv["invoice_id"], {})
        internal.append(
            _classify(inv, matches[inv["invoice_id"]], entry.get("flags", set()),
                      entry.get("texts", []))
        )

    # Open balances after the invoice pass, for orphan amount-recovery.
    open_invoices = [
        (inv, ctx["remaining"])
        for inv, ctx in zip(invoices, internal)
        if ctx["status"] in ("Partial Match", "Unmatched") and ctx.get("remaining")
    ]

    for pay in payments:
        if pay["payment_id"] not in used:
            internal.append(_orphan_result(pay, open_invoices))

    return [_to_output(ctx, use_llm) for ctx in internal]
