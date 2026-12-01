# Invoice Agent: invoice PDF to a reasoned AP decision

**Live:** https://zamp-ouag.onrender.com (free tier: the first visit after idle can take ~30-60 s to wake up)

A working accounts-payable process: drop in a vendor invoice (digital PDF, scanned PDF or photo) and it goes through
8 visible stages and ends in **Approve**, **Hold for review** or **Reject**, with the exact reasons and the next step.
Approved invoices are posted to a ledger and consume purchase-order balances, so later invoices are checked against
real history (split billing, duplicates).

**Core design choice: AI reads, rules decide.** The AI model (Gemini on the free tier, or Claude; set by
`EXTRACTOR`) only *extracts* structured fields (with a confidence score per
field) from messy documents. Every decision is made by deterministic, unit-tested Python rules, so each outcome can be
explained and audited, and text inside a document can't talk the system into paying (prompt-injection safe).

## The pipeline

```
 Upload / sample
      │
 1 Intake ───────── hash file, detect digital vs scanned vs image
 2 Read with AI ─── Claude (vision) → typed JSON + per-field confidence; nulls, never guesses
 3 Validate ─────── required fields, line math, subtotal + tax = total, GST-inclusive back-calc, dates, GSTIN format, low confidence
 4 Vendor ───────── GSTIN exact match, else fuzzy name/alias match; blocked/unknown vendors
 5 PO match ─────── explicit PO, or infer from vendor's open POs by line items (flags ambiguity)
 6 Reconcile ────── vs REMAINING PO balance (net of tax), tolerance, unit price vs PO, tax rate vs PO
 7 Duplicates ───── identical file, normalised invoice no. (INV-0457 = INV-457), same amount within 7 days
 8 Decide & post ── reject > hold > approve; approved → ledger + PO balance updated
```

Tolerance: ±2% or ₹500, whichever is lower (configurable). Confidence threshold: 0.80.

## Demo scenarios (`data/samples`, run in this order after an admin reset)

| # | Invoice | What it shows | Expected |
|---|---------|---------------|----------|
| 1 | Sahyadri Electricals | Happy path: clean PDF, exact PO match, CGST+SGST | Approve |
| 2 | Brightline IT, phase 1 | Split PO: first part of a ₹1,00,000 PO | Approve |
| 3 | Brightline IT, phase 2 | Split PO over-billing: ₹48,000 vs ₹40,000 remaining | **Hold** |
| 4 | Northwind INV-0457 | Original freight invoice | Approve |
| 5 | Northwind INV-457 | Same invoice resubmitted with a reformatted number as an "overdue reminder" | **Reject** |
| 6 | Kaveri Packaging | No PO number + GST-inclusive prices → PO inferred, tax back-calculated | Approve |
| 7 | Acme (scanned) | Image-only, rotated, noisy scan read by vision | Approve |
| 8 | Zenith FM | Vendor is blocked in the vendor master | **Reject** |
| 9 | Kaveri Packaging (messy) | No invoice number, and the printed total doesn't add up (₹22,500 + ₹4,050 ≠ ₹27,450) | **Hold** |

`python scripts/run_samples.py` runs all nine and checks the outcomes.

## Assumptions
- Buyer is an Indian company; invoices in INR with GST (CGST+SGST or IGST). Amounts compared **net of tax** against POs.
- The procurement system is represented by `data/vendors.csv`, `purchase_orders.csv`, `po_lines.csv`.
- Only approved invoices consume PO balance; held invoices wait for a human.
- A reformatted invoice number for the same vendor is treated as a duplicate (reject). Same amount + close date
  with a different number is only *possibly* a duplicate (hold), because repeat orders are legitimate.
- Fast deterministic stages are given a minimum display time of 250 ms so the live view is readable. Real stage
  timings are shown.

## Security
- Secrets come only from environment variables (`.env` is git-ignored; `.env.example` has placeholders). The API key stays server-side.
- Public: run invoices, view results. Admin-only (reset/delete): argon2id-hashed password, signed HttpOnly +
  SameSite=Strict session cookie, CSRF token on every change, login rate-limited.
- Uploads: PDF/PNG/JPG only, verified by magic bytes, 10 MB / 10 pages max, encrypted PDFs refused,
  processed in memory, never stored or served back.
- Strict CSP (no inline scripts/styles), HSTS, X-Frame-Options DENY, nosniff, Referrer/Permissions-Policy.
  No CORS (same-origin only). The frontend never parses data as HTML.
- Rate limits per IP (runs 10/min, login 5/min). Generic error messages to clients. `/docs` off in production.
- ORM-parameterised queries only; Postgres over TLS; run as a non-root user in Docker.
- Checks: `pytest` (32 tests incl. auth/CSRF/upload abuse/headers/AI model fallback), `pip-audit` (no known vulns), `detect-secrets`.

## Run locally
```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements-dev.txt
copy .env.example .env
powershell -ExecutionPolicy Bypass -File scripts\set_api_key.ps1   # stores a Gemini (free) or Claude key, hidden input
.\.venv\Scripts\python -m uvicorn app.main:app --reload
```
Open http://localhost:8000. Tests: `.\.venv\Scripts\python -m pytest`. UI checks (server running):
`python scripts/ui_check.py`. Admin password hash: `python scripts/hash_password.py`.

## Deploy (Render + Neon Postgres)
1. Create a free Neon Postgres database and copy its connection string.
2. Push this folder to a GitHub repo, then in Render choose **New → Blueprint** and point it at the repo (uses `render.yaml` + `Dockerfile`).
3. Set `GEMINI_API_KEY` (or `EXTRACTOR=claude` + `ANTHROPIC_API_KEY`), `DATABASE_URL` (Neon string), `ADMIN_PASSWORD_HASH`, and optional `CONTACT_*`.
   Migrations run automatically on start (`alembic upgrade head`).

## Stack
FastAPI (async) · Server-Sent Events for the live view · SQLAlchemy 2 + Alembic (SQLite locally, Postgres in prod) ·
Gemini (google-genai) or Anthropic SDK, both with structured outputs from one Pydantic schema · RapidFuzz · vanilla HTML/CSS/JS (no build step).

## What I'd build next
Email-inbox ingestion · multi-page / multi-invoice PDFs · approval workflow with reviewer assignment for held
invoices · vendor bank-detail change detection · multi-currency · ERP export (Tally/SAP) · per-vendor tolerances ·
evaluation set measuring extraction accuracy per field.
