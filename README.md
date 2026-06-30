# Invoice / Payment Reconciliation Assistant

A small, explainable assistant that helps a finance back-office team reconcile
**invoices** against **payments**, using messy real-world signals (typos,
partial payments, discounts, duplicates, wrong currency, missing references).

> Design principle: **financial decisions are 100% rule-based.** AI is used only
> to (a) interpret operational notes and (b) write the plain-English
> explanation. An LLM can never change a match, a status, or a balance.

---

## How to run

```bash
# 1. (optional) install extras — the engine runs on the stdlib alone
pip install -r requirements.txt

# 2. run the reconciliation
python main.py                      # prints a table + details, writes output.json

# useful flags
python main.py --status Suspicious  # filter the table by one status
python main.py --no-details         # table only
python main.py --json result.json   # choose output path
python main.py --use-llm            # rephrase explanations with Claude (needs API key)

# 3. run the tests
pytest -q

# 4. (bonus) launch the web UI
streamlit run app.py
```

### Web UI (bonus)

`streamlit run app.py` opens a simple dashboard over the **same engine**:
status summary counts, a color-coded results table, status/search filters, a
per-row explanation panel, an "Use Claude for explanations" toggle, and a JSON
download button. It contains zero matching logic — it only renders what
`reconcile.reconcile()` returns.

No API key, no database, and no network are required for the core flow.
`rapidfuzz` is optional: if it is not installed, vendor-name similarity falls
back to the standard-library `difflib` automatically.

### Example output

```
INVOICE   PAYMENT(S)          STATUS         CONF  REMAINING  SUGGESTED ACTION
INV-1001  PAY-9001            Matched        0.95  -          Auto-match - no action needed
INV-1003  PAY-9003            Partial Match  0.85  1,300.00   Keep invoice open - await remaining balance
INV-1007  PAY-9007, PAY-9008  Suspicious     0.80  -          Manual review - possible duplicate payment
INV-1008  PAY-9009            Needs Review   0.60  -          Manual review required
-         PAY-9010            Unmatched      0.00  -          Investigate - payment with no matching invoice
```

Each result in `output.json` has all required fields: `invoice_id`,
`matched_payment_ids`, `status`, `confidence`, `remaining_balance`,
`suggested_action`, `explanation`.

---

## Matching strategy

The engine runs three phases (`reconcile.py`):

### 1. Match (which payment belongs to which invoice)
Two passes, strongest signal first:

1. **Explicit reference / PO** (`matching.py`). Payment references are free
   text (`"Payment for invoice 1001"`, `"INV1002"`, `"Partial payment PO-8893"`).
   Regex extracts invoice numbers and PO numbers **separately**, so we know
   *which* signal matched (an invoice id is treated as stronger than a PO).
2. **Vendor-name fuzzy fallback** — only for invoices still unmatched, only over
   payments not already consumed. Uses `rapidfuzz` token-sort similarity
   (threshold 85). On this dataset every invoice is resolved in pass 1, so the
   fallback is a safety net for data where references are missing.

### 2. Classify (what does the match mean)
Compares **amount** and **currency** to assign exactly one status:

| Status         | Rule |
|----------------|------|
| **Matched**       | Clear reference/PO + currency match + amount exact (or a small shortfall confirmed as a discount). `remaining_balance = 0`. |
| **Partial Match** | Clear reference/PO + amount short of the invoice (> discount tolerance). `remaining_balance = invoice − paid`. |
| **Suspicious**    | Two or more payments cover the same invoice for the same amount → likely duplicate. Never auto-approved. |
| **Needs Review**  | Conflicting signals: currency mismatch (e.g. EUR vs USD), overpayment, or an amount-only orphan suggestion. |
| **Unmatched**     | An invoice with no payment, **or** a payment with no invoice. |

**Confidence** is a transparent additive score over independent signals
(reference/PO weight + amount state + currency match + vendor similarity),
capped per status (Suspicious ≤ 0.80, Needs Review ≤ 0.60). It is fully
inspectable — see `_confidence()` in `reconcile.py`.

### 3. Orphan sweep (payments nobody used)
After the invoice pass, any unused payment is examined: if its amount and
currency match the open balance of exactly one invoice, it is surfaced as a
**Needs Review** *suggestion* (never an auto-match — amount alone is ambiguous).
Otherwise it is **Unmatched / Investigate**.

---

## Where AI is used

| Step | What AI does | Decision impact | Fallback |
|------|--------------|-----------------|----------|
| Note flag extraction (`notes.py`) | With `--use-llm`, Claude reads each free-text note and returns structured flags (`duplicate`, `partial`, `discount`, `currency_review`, `typo`). | Flags only **nudge** classification; structured checks still gate every decision. | Deterministic keyword extractor (default, offline). |
| Explanations (`explain.py`) | Rewrites the already-decided facts into one operator-friendly sentence. | **None.** Status/confidence/balance are final before the LLM sees them. | Deterministic template renderer (default). |

Both steps share one contract and one safe-fallback path (`llm.py`).

### Why note extraction is the right place for the LLM (and how it's guarded)
Free-text notes vary by author ("sent twice" vs "lo mandaron repetido"), which is
exactly what an LLM handles well and keyword matching handles badly. So the LLM
acts as a **translator** (messy text → structured flags), never as a decision
maker. Guardrails:

- **Closed-set output**: the LLM may only emit tags from `ALLOWED_FLAGS`; anything
  else is dropped in `_parse_flags()` (validated, with a unit test), so a
  hallucinated tag can't reach the rule engine.
- **Notes are secondary**: e.g. the duplicate at INV-1007 is caught by the
  structural rule (two equal payments on one invoice) *independently* of the
  note, so a missed flag degrades gracefully instead of producing a wrong
  financial decision.
- **Fallback**: no key / error / invalid JSON → deterministic keyword extractor.

Invoice resolution (which invoice a note refers to) stays fully deterministic,
since invoice ids and PO numbers don't vary.

### Intended LLM prompt & guardrails (`--use-llm`)
When `--use-llm` is set **and** `ANTHROPIC_API_KEY` is present, explanations are
generated by Claude (`claude-haiku-4-5` — a small, fast model, since this is
low-stakes rephrasing). The prompt (in `explain.build_llm_prompt`) enforces:

- Do **not** change/recompute the decision, status, amounts, or confidence.
- Do **not** invent any fact not in the structured input.
- Plain English, neutral tone, no markdown.

Any error (no key, network failure, bad response) **falls back to the
deterministic template** — the tool can never fail because the LLM did. No
secrets are committed; the key is read from the environment.

---

## Edge cases handled

| Case | Example | Result |
|------|---------|--------|
| Payer-name typo | `ACME Logistcs` vs `ACME Logistics` | Matched (exact amount + ref) |
| Reference format drift | `INV1002`, `invoice 1001`, `PO-8893` | normalized + Matched |
| Partial payment | Blue Ocean 3,000 of 4,300 | Partial Match, remaining 1,300 |
| Discount / adjustment | Delta 1,490 vs 1,500 (note: 10 USD discount) | Matched (discount), remaining 0 |
| Duplicate payment | Prime Retail Ops pays INV-1007 twice | Suspicious, both payment ids listed |
| Wrong currency | Nova pays EUR on a USD invoice | Needs Review |
| Unknown payer but valid PO | `Unknown Vendor` + PO-8894 exact | Matched (lower confidence, flagged) |
| Invoice with no payment | INV-1009 | Unmatched (follow up) |
| Payment with no invoice | Random Supplier, 600 USD | Unmatched (investigate) |

Both *kinds* of `Unmatched` are distinguished: an unpaid invoice (a receivable
risk) vs an unapplied payment (money that can't be booked).

---

## What I'd improve with more time

- **Multi-payment installment plans** (sum of several payments == invoice) and
  amount-recovery for orphans across more statuses.
- **Configurable thresholds per vendor** (some vendors always abbreviate names).
- **Persistence + manual-review workflow**: approve/reject/resolve states and an
  audit trail (who changed a decision and when).
- **A REST endpoint** (`GET /reconciliation`) over the same engine, to complement
  the existing CLI and Streamlit UI.
- **FX handling** so currency-mismatch cases can be reconciled at an exchange rate
  instead of always going to manual review.

---

## Project layout

```
data_ingestion.py   # load invoices.csv, payments.csv, notes.json -> list[dict]
matching.py         # signal extraction (regex refs, vendor similarity)
notes.py            # note interpretation -> per-invoice flags (mock AI layer)
reconcile.py        # the engine: match -> classify -> orphan sweep
explain.py          # plain-English explanations (mock template + optional LLM)
main.py             # CLI: table + details + output.json
tests/              # pytest: matching logic + every edge case
data/               # sample invoices, payments, notes
```
