"""Plain-English explanations for each reconciliation result.

WHERE AI FITS: explanations are the *only* place AI is used, and even here it is
optional. The decision (status, confidence, balance) is already made by the
rule engine. The LLM, if enabled, only rephrases the structured facts we hand
it -- it can never change a decision.

Two modes:
  * mock (default): a deterministic template renderer. Runs offline, no key,
    fully reproducible -- ideal for finance where outputs must be auditable.
  * llm  (opt-in via use_llm=True + ANTHROPIC_API_KEY): sends the SAME structured
    facts to Claude to produce a friendlier sentence, with a strict guardrail
    prompt and an automatic fallback to the mock text on any error.
"""

from __future__ import annotations

import os
import sys

# Small, fast model: explanations are low-stakes text rephrasing, not decisions.
DEFAULT_MODEL = "claude-haiku-4-5"

# We warn only once (not per row) when the LLM was requested but unavailable.
_warned = False


def _warn_once(reason: str) -> None:
    global _warned
    if not _warned:
        print(f"[warn] --use-llm requested but using template fallback: {reason}",
              file=sys.stderr)
        _warned = True


def _ensure_ssl_certs() -> None:
    """Some conda envs set SSL_CERT_FILE to a path that no longer exists, which
    makes httpx (and therefore the Anthropic client) raise FileNotFoundError.
    If that variable points at a missing file, repair it with certifi's bundle.
    """
    cert = os.environ.get("SSL_CERT_FILE")
    if cert and not os.path.exists(cert):
        try:
            import certifi

            os.environ["SSL_CERT_FILE"] = certifi.where()
        except ImportError:
            os.environ.pop("SSL_CERT_FILE", None)


def _fmt(amount, currency) -> str:
    if amount is None:
        return "n/a"
    return f"{amount:,.2f} {currency}".strip()


def render_template(ctx: dict) -> str:
    """Deterministic 'mock AI' explanation built only from rule-engine facts."""
    status = ctx["status"]
    pays = ", ".join(ctx["payment_ids"]) if ctx["payment_ids"] else "no payment"
    note = " ".join(ctx.get("note_texts", []))
    note_suffix = f" Ops note: \"{note}\"" if note else ""

    if status == "Matched":
        base = (
            f"Payment {pays} matches invoice {ctx['invoice_id']} "
            f"({_fmt(ctx['inv_amount'], ctx['inv_currency'])})."
        )
        reason = []
        if ctx.get("match_type") == "invoice_id":
            reason.append("the reference cites the invoice id")
        elif ctx.get("match_type") == "po_number":
            reason.append(f"the reference cites {ctx['po_number']}")
        if ctx.get("amount_state") == "exact":
            reason.append("the amount is exact")
        elif ctx.get("amount_state") == "discount":
            reason.append(
                f"a {_fmt(ctx['discount'], ctx['inv_currency'])} discount was applied"
            )
        if ctx.get("vendor_sim", 100) < 80:
            reason.append(
                f"the payer name '{ctx['payer_name']}' does not closely match "
                f"the vendor '{ctx['vendor']}', which lowers confidence"
            )
        elif ctx.get("vendor_sim", 100) < 99:
            reason.append(
                f"the payer name '{ctx['payer_name']}' is a minor variant of "
                f"'{ctx['vendor']}'"
            )
        return base + " Reason: " + "; ".join(reason) + "." + note_suffix

    if status == "Partial Match":
        return (
            f"Payment {pays} references invoice {ctx['invoice_id']} and covers "
            f"{_fmt(ctx['paid_amount'], ctx['inv_currency'])} of "
            f"{_fmt(ctx['inv_amount'], ctx['inv_currency'])}. Remaining balance "
            f"{_fmt(ctx['remaining'], ctx['inv_currency'])}." + note_suffix
        )

    if status == "Suspicious":
        return (
            f"Payments {pays} all match invoice {ctx['invoice_id']} for the same "
            f"amount ({_fmt(ctx['inv_amount'], ctx['inv_currency'])}). This looks "
            f"like a duplicate payment and should not be auto-approved." + note_suffix
        )

    if status == "Needs Review":
        if ctx.get("reason") == "currency_mismatch":
            return (
                f"Payment {pays} references invoice {ctx['invoice_id']} with a "
                f"matching amount, but it is in {ctx['pay_currency']} while the "
                f"invoice is in {ctx['inv_currency']}. Currency mismatch requires "
                f"manual review." + note_suffix
            )
        if ctx.get("reason") == "amount_suggestion":
            return (
                f"Payment {pays} has no invoice reference, but its amount "
                f"({_fmt(ctx['paid_amount'], ctx['pay_currency'])}) matches the open "
                f"balance of invoice {ctx['invoice_id']}. Possible unlabeled payment "
                f"-- verify before applying." + note_suffix
            )
        if ctx.get("reason") == "overpayment":
            return (
                f"Payment {pays} exceeds invoice {ctx['invoice_id']} "
                f"({_fmt(ctx['paid_amount'], ctx['pay_currency'])} vs "
                f"{_fmt(ctx['inv_amount'], ctx['inv_currency'])}). Review for "
                f"overpayment or wrong invoice." + note_suffix
            )
        return f"Invoice {ctx['invoice_id']} needs manual review." + note_suffix

    if status == "Unmatched":
        if ctx.get("orphan"):
            return (
                f"Payment {pays} ({_fmt(ctx['paid_amount'], ctx['pay_currency'])}) "
                f"has no invoice reference and the payer '{ctx.get('payer_name', '')}' "
                f"does not match any vendor. No open invoice has a matching balance. "
                f"Investigate manually." + note_suffix
            )
        return (
            f"Invoice {ctx['invoice_id']} "
            f"({_fmt(ctx['inv_amount'], ctx['inv_currency'])}) has no matching "
            f"payment. Follow up with the vendor." + note_suffix
        )

    return f"Invoice {ctx['invoice_id']}: {status}."


# --- optional real LLM (opt-in, never required) ------------------------------

def build_llm_prompt(ctx: dict, facts: str) -> str:
    """The exact instruction we would send Claude. Documented for transparency."""
    return (
        "You are a finance reconciliation assistant. Rewrite the STRUCTURED FACTS "
        "below into ONE clear sentence for a finance operator.\n"
        "Hard rules:\n"
        "- Do NOT change, second-guess, or recompute the decision, status, amounts, "
        "or confidence. They are final.\n"
        "- Do NOT invent any fact that is not present below.\n"
        "- Plain English, neutral tone, no markdown.\n\n"
        f"STRUCTURED FACTS:\n{facts}\n"
    )


def llm_explain(ctx: dict) -> str:
    """Try Claude; fall back to the deterministic template on ANY problem."""
    fallback = render_template(ctx)
    if not os.getenv("ANTHROPIC_API_KEY"):
        _warn_once("ANTHROPIC_API_KEY not set")
        return fallback
    try:
        import anthropic  # imported lazily so the tool runs without the dep

        _ensure_ssl_certs()
        facts = "; ".join(f"{k}={v}" for k, v in ctx.items() if v not in (None, [], ""))
        client = anthropic.Anthropic()
        msg = client.messages.create(
            model=DEFAULT_MODEL,
            max_tokens=160,
            messages=[{"role": "user", "content": build_llm_prompt(ctx, facts)}],
        )
        text = msg.content[0].text.strip()
        return text or fallback
    except Exception as exc:
        # Safe fallback: a finance tool must never fail because the LLM did.
        _warn_once(f"{type(exc).__name__}: {exc}")
        return fallback


def explain(ctx: dict, use_llm: bool = False) -> str:
    return llm_explain(ctx) if use_llm else render_template(ctx)
