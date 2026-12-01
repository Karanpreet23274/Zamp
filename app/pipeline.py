"""Pipeline orchestrator: runs the 8 stages, persists results and streams live events to the UI."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal

from pypdf import PdfReader
from sqlalchemy import select

from . import rules
from .config import get_settings
from .db import LedgerEntry, PurchaseOrder, Run, SessionLocal, StageEvent, Vendor, utcnow
from .extract import ExtractionError, get_extractor
from .schemas import InvoiceExtraction, StageResult

log = logging.getLogger("invoice_agent.pipeline")

STAGES = [
    ("intake", "Receive document"),
    ("extract", "Read invoice with AI"),
    ("validate", "Validate fields & math"),
    ("vendor", "Verify vendor"),
    ("po", "Match purchase order"),
    ("reconcile", "Reconcile amounts"),
    ("duplicate", "Check for duplicates"),
    ("decision", "Decide & post"),
]
STAGE_INDEX = {k: i for i, (k, _) in enumerate(STAGES)}
MIN_STAGE_MS = 250  # keeps fast deterministic stages visible in the live view

# Serialises the read-ledger -> decide -> post section so two concurrent runs can't both consume
# the same PO balance. (Single app instance; with several instances use SELECT ... FOR UPDATE.)
_posting_lock = asyncio.Lock()
_tasks: set[asyncio.Task] = set()


# ------------------------------------------------------------------ live event bus
class EventBus:
    def __init__(self) -> None:
        self._subs: dict[str, list[asyncio.Queue]] = defaultdict(list)

    def subscribe(self, run_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._subs[run_id].append(q)
        return q

    def unsubscribe(self, run_id: str, q: asyncio.Queue) -> None:
        subs = self._subs.get(run_id, [])
        if q in subs:
            subs.remove(q)
        if not subs:
            self._subs.pop(run_id, None)

    def publish(self, run_id: str, event: dict) -> None:
        for q in list(self._subs.get(run_id, [])):
            q.put_nowait(event)


bus = EventBus()


def detect_kind(data: bytes, media_type: str) -> tuple[str, int]:
    if media_type != "application/pdf":
        return "image", 1
    import io
    reader = PdfReader(io.BytesIO(data))
    pages = len(reader.pages)
    text = "".join((p.extract_text() or "") for p in reader.pages[:3]).strip()
    return ("text_pdf" if len(text) > 40 else "scanned_pdf"), pages


async def create_run(data: bytes, filename: str, source: str, media_type: str) -> str:
    run_id = str(uuid.uuid4())
    sha = hashlib.sha256(data).hexdigest()
    async with SessionLocal() as s:
        s.add(Run(id=run_id, source=source, filename=filename[:255], file_sha256=sha,
                  extractor=get_extractor().name, status="running"))
        await s.commit()
    _spawn(execute(run_id, data, media_type, sha))
    return run_id


async def create_recheck(parent: Run) -> str:
    """Run every rule again for an earlier run, reusing its AI reading.

    Uploaded files are never stored, so a re-check cannot re-read the document; it doesn't need to: the
    extraction is kept on the run. Only the rules run again, against today's vendor master, POs and ledger.
    """
    run_id = str(uuid.uuid4())
    async with SessionLocal() as s:
        s.add(Run(id=run_id, source="recheck", filename=parent.filename, file_sha256=parent.file_sha256,
                  extractor=parent.extractor, status="running", parent_run_id=parent.id))
        await s.commit()
    reuse = {"extraction": parent.extraction, "parent_id": parent.id, "file_kind": parent.file_kind,
             "extractor": parent.extractor}
    _spawn(execute(run_id, b"", "", parent.file_sha256, reuse=reuse))
    return run_id


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


class _Ctx:
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.findings: list[rules.Finding] = []


async def _stage(ctx: _Ctx, key: str, fn) -> StageResult:
    """Run one stage: publish 'running', execute, persist + publish the final state."""
    idx = STAGE_INDEX[key]
    title = STAGES[idx][1]
    bus.publish(ctx.run_id, {"type": "stage", "seq": idx * 2, "stage": key, "title": title, "status": "running",
                             "message": "Working…", "detail": {}, "duration_ms": 0})
    t0 = time.perf_counter()
    status, message, detail = await fn()
    elapsed = (time.perf_counter() - t0) * 1000
    if elapsed < MIN_STAGE_MS:
        await asyncio.sleep((MIN_STAGE_MS - elapsed) / 1000)
    result = StageResult(stage=key, title=title, status=status, message=message, detail=_jsonable(detail),
                         duration_ms=int(elapsed))
    async with SessionLocal() as s:
        s.add(StageEvent(run_id=ctx.run_id, seq=idx * 2 + 1, stage=key, title=title, status=status,
                         message=message, detail=result.detail, duration_ms=result.duration_ms))
        await s.commit()
    bus.publish(ctx.run_id, {"type": "stage", "seq": idx * 2 + 1, **result.model_dump()})
    return result


def _status_for(findings: list[rules.Finding]) -> str:
    if any(f.severity == "reject" for f in findings):
        return "failed"
    if any(f.severity == "hold" for f in findings):
        return "warning"
    return "passed"


def _jsonable(obj):
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    return obj


def _msg(findings: list[rules.Finding], ok: str) -> str:
    return " ".join(f.message for f in findings) if findings else ok


async def _skip_rest(ctx: _Ctx, after: str, reason: str) -> None:
    for key, _ in STAGES[STAGE_INDEX[after] + 1:-1]:
        await _stage(ctx, key, lambda: _const("skipped", reason, {}))


async def _const(status, message, detail):
    return status, message, detail


async def execute(run_id: str, data: bytes, media_type: str, sha: str, reuse: dict | None = None) -> None:
    settings = get_settings()
    ctx = _Ctx(run_id)
    started = time.perf_counter()
    state: dict = {}
    try:
        # 1. Intake ------------------------------------------------------------------------------
        async def intake():
            if reuse:
                state["kind"] = reuse.get("file_kind")
                return "passed", "Re-check of an earlier run: same document, checked again against today's data.", \
                    {"rechecks_run_id": reuse["parent_id"], "sha256": sha[:16] + "…"}
            kind, pages = await asyncio.to_thread(detect_kind, data, media_type)
            state["kind"] = kind
            label = {"text_pdf": "Digital PDF with a text layer", "scanned_pdf": "Scanned PDF (no text layer) - AI will read the image",
                     "image": "Image file - AI will read the image"}[kind]
            return "passed", f"{label}. {pages} page{'s' if pages != 1 else ''}, {len(data) / 1024:.0f} KB.", \
                {"file_kind": kind, "pages": pages, "sha256": sha[:16] + "…", "bytes": len(data)}
        await _stage(ctx, "intake", intake)

        # 2. Extract -----------------------------------------------------------------------------
        async def extract():
            if reuse:
                ex = InvoiceExtraction.model_validate(reuse["extraction"])
                state["ex"] = ex
                return "passed", "Reused the earlier reading of this invoice; no new AI call.", \
                    {"extraction": ex.model_dump(), "model": f"reused from earlier run ({reuse.get('extractor')})",
                     "reused_from_run_id": reuse["parent_id"]}
            try:
                ex, meta = await get_extractor().extract(data, media_type, sha)
            except ExtractionError as e:
                state["extract_error"] = str(e)
                return "failed", str(e), {}
            state["ex"] = ex
            n = sum(1 for k in ("vendor_name", "invoice_number", "invoice_date", "total") if getattr(ex, k))
            return "passed", f"Read {n}/4 key fields and {len(ex.line_items)} line item{'s' if len(ex.line_items) != 1 else ''}.", \
                {"extraction": ex.model_dump(), **meta}
        await _stage(ctx, "extract", extract)

        if "ex" not in state:
            await _skip_rest(ctx, "extract", "Skipped - nothing to check without extracted data.")
            reason = rules.Finding("EXTRACTION_FAILED", "hold", state.get("extract_error", "Extraction failed."))
            outcome = {"decision": "HOLD", "headline": "Could not read this document automatically - route to manual processing.",
                       "next_action": "Process manually or retry the run.", "reasons": [reason.to_dict()]}
            await _stage(ctx, "decision", lambda: _const("warning", outcome["headline"], outcome))
            await _finish(run_id, state, outcome, started, status="error", error=state.get("extract_error"))
            return
        ex: InvoiceExtraction = state["ex"]

        # 3. Validate ----------------------------------------------------------------------------
        async def validate():
            f, detail = rules.validate_fields(ex, rules.today(), settings.min_field_confidence,
                                              settings.max_invoice_age_days, settings.amount_tolerance_pct,
                                              settings.amount_tolerance_abs)
            ctx.findings += f
            state["net"] = Decimal(detail["net_amount"]) if detail.get("net_amount") else None
            state["tax"] = Decimal(detail["tax_amount"]) if detail.get("tax_amount") else None
            state["total"] = rules.money(ex.total)
            return _status_for(f), _msg(f, "All required fields present; line items, tax and total add up."), \
                {"findings": [x.to_dict() for x in f], **detail}
        await _stage(ctx, "validate", validate)

        if any(f.rule == "NOT_AN_INVOICE" for f in ctx.findings):
            await _skip_rest(ctx, "validate", "Skipped - document is not an invoice.")
        else:
            async with _posting_lock:
                async with SessionLocal() as s:
                    vendors = [rules.VendorRec(v.vendor_id, v.name, v.aliases or [], v.gstin, v.status)
                               for v in (await s.scalars(select(Vendor))).all()]
                    pos = [rules.PORec(p.po_number, p.vendor_id, p.status, p.net_amount, p.billed_amount, p.tax_rate_percent,
                                       [rules.POLineRec(l.description, l.quantity, l.unit_price) for l in p.lines])
                           for p in (await s.scalars(select(PurchaseOrder))).all()]
                    ledger = [rules.LedgerRec(e.vendor_id, e.invoice_number, e.invoice_number_norm, e.invoice_date,
                                              e.total, e.file_sha256, e.run_id)
                              for e in (await s.scalars(select(LedgerEntry))).all()]

                # 4. Vendor --------------------------------------------------------------------
                async def vendor():
                    v, f, detail = rules.match_vendor(ex, vendors)
                    ctx.findings += f
                    state["vendor"] = v
                    how = "on GSTIN" if detail.get("method", "").startswith("GSTIN") else f"by name (score {detail.get('score')})"
                    ok = f"{v.name} ({v.vendor_id}) is an approved vendor, matched {how}." if v else ""
                    return _status_for(f), _msg(f, ok), {"vendor": v.__dict__ if v else None, **detail}
                await _stage(ctx, "vendor", vendor)

                # 5. PO match ------------------------------------------------------------------
                async def po_match():
                    po, f, detail = rules.match_po(ex, state["vendor"], pos, state.get("net"), settings.po_inference_min_score)
                    ctx.findings += f
                    state["po"] = po
                    ok = f"Matched {po.po_number}: net {rules.fmt_inr(po.net_amount)}, {rules.fmt_inr(po.billed_amount)} billed so far." if po else ""
                    if po and f and all(x.severity == "info" for x in f):
                        ok, f_msg = "", _msg(f, "")
                        return "passed", f_msg, {"po_number": po.po_number, **detail}
                    return _status_for(f), _msg(f, ok), {"po_number": po.po_number if po else None, **detail}
                await _stage(ctx, "po", po_match)

                # 6. Reconcile -----------------------------------------------------------------
                async def reconcile():
                    if state.get("po") is None:
                        return "skipped", "Skipped - no purchase order to reconcile against.", {}
                    f, detail = rules.reconcile(ex, state["po"], state.get("net"), state.get("tax"),
                                                settings.amount_tolerance_pct, settings.amount_tolerance_abs)
                    ctx.findings += f
                    ok = (f"Invoice net {rules.fmt_inr(state.get('net'))} fits within the remaining PO balance "
                          f"of {rules.fmt_inr(state['po'].remaining)}; prices and tax rate match the PO.")
                    status = _status_for(f)
                    return status, (ok if status == "passed" and not f else _msg(f, ok)), {"findings": [x.to_dict() for x in f], **detail}
                await _stage(ctx, "reconcile", reconcile)

                # 7. Duplicates ----------------------------------------------------------------
                async def duplicate():
                    f, detail = rules.check_duplicates(ex, state.get("vendor"), sha, state.get("total"), ledger,
                                                       settings.near_duplicate_window_days)
                    ctx.findings += f
                    return _status_for(f), _msg(f, f"No duplicates among {detail.get('checked_against', 0)} posted "
                                                   f"invoice(s) from this vendor."), detail
                await _stage(ctx, "duplicate", duplicate)

                # 8. Decision + posting --------------------------------------------------------
                v, po = state.get("vendor"), state.get("po")
                outcome = rules.decide(ctx.findings, v.name if v else ex.vendor_name, state.get("total"),
                                       po.po_number if po else ex.po_reference)

                async def decision():
                    if outcome["decision"] == "APPROVE":
                        await _post_to_ledger(run_id, ex, v, po, sha, state)
                    status = {"APPROVE": "passed", "HOLD": "warning", "REJECT": "failed"}[outcome["decision"]]
                    return status, outcome["headline"], outcome
                await _stage(ctx, "decision", decision)
                await _finish(run_id, state, outcome, started)
                return

        outcome = rules.decide(ctx.findings, ex.vendor_name, state.get("total"), None)
        await _stage(ctx, "decision", lambda: _const("failed", outcome["headline"], outcome))
        await _finish(run_id, state, outcome, started)
    except Exception as e:  # noqa: BLE001 - last-resort guard so a run never hangs in 'running'
        log.exception("Run %s crashed", run_id)
        outcome = {"decision": "HOLD", "headline": "Processing error - route to manual review.",
                   "next_action": "Retry the run; if it fails again, process manually.",
                   "reasons": [{"rule": "INTERNAL_ERROR", "severity": "hold", "message": "Unexpected processing error."}]}
        await _finish(run_id, state, outcome, started, status="error", error=type(e).__name__)


async def _post_to_ledger(run_id, ex, vendor, po, sha, state) -> None:
    async with SessionLocal() as s:
        s.add(LedgerEntry(run_id=run_id, vendor_id=vendor.vendor_id, invoice_number=ex.invoice_number or "",
                          invoice_number_norm=rules.normalize_invoice_number(ex.invoice_number),
                          invoice_date=ex.invoice_date, file_sha256=sha, po_number=po.po_number if po else None,
                          net_amount=state.get("net") or Decimal("0"), total=state.get("total") or Decimal("0")))
        if po is not None and state.get("net") is not None:
            db_po = await s.get(PurchaseOrder, po.po_number)
            db_po.billed_amount = db_po.billed_amount + state["net"]
        await s.commit()


async def _finish(run_id, state, outcome, started, status="completed", error=None) -> None:
    ex: InvoiceExtraction | None = state.get("ex")
    v, po = state.get("vendor"), state.get("po")
    async with SessionLocal() as s:
        run = await s.get(Run, run_id)
        run.status = status
        run.error = error
        run.finished_at = utcnow()
        run.duration_ms = int((time.perf_counter() - started) * 1000)
        run.file_kind = state.get("kind")
        run.decision = outcome["decision"]
        run.headline = outcome["headline"]
        run.next_action = outcome["next_action"]
        run.reasons = outcome["reasons"]
        if ex is not None:
            run.extraction = ex.model_dump()
            run.vendor_name = v.name if v else ex.vendor_name
            run.vendor_id = v.vendor_id if v else None
            run.invoice_number = ex.invoice_number
            run.invoice_date = ex.invoice_date
            run.po_number = po.po_number if po else ex.po_reference
            run.total = state.get("total")
            run.currency = ex.currency
        await s.commit()
        summary = run_summary(run)
    bus.publish(run_id, {"type": "done", "run": summary})


def _iso_utc(dt: datetime | None) -> str | None:
    """SQLite returns naive datetimes; they are stored in UTC, so mark them as such for the browser."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def run_summary(run: Run) -> dict:
    return {
        "id": run.id, "created_at": _iso_utc(run.created_at), "status": run.status,
        "source": run.source, "filename": run.filename, "file_kind": run.file_kind, "extractor": run.extractor,
        "decision": run.decision, "headline": run.headline, "next_action": run.next_action, "reasons": run.reasons or [],
        "vendor_name": run.vendor_name, "vendor_id": run.vendor_id, "invoice_number": run.invoice_number,
        "invoice_date": run.invoice_date, "po_number": run.po_number,
        "total": str(run.total) if run.total is not None else None, "currency": run.currency,
        "duration_ms": run.duration_ms, "parent_run_id": run.parent_run_id,
    }
