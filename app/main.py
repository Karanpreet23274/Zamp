"""FastAPI application: pages, JSON API, live run stream (SSE) and admin endpoints."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager
from decimal import Decimal

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from sqlalchemy import func, or_, select
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import onboarding, pipeline
from .config import ROOT, get_settings
from .db import PurchaseOrder, Run, SessionLocal, StageEvent, Vendor, create_all
from .extract import get_extractor
from .rules import fmt_inr
from .security import (
    SecurityHeadersMiddleware, clear_session, issue_session, limiter, new_csrf, read_session, require_admin,
    safe_display_name, validate_upload, verify_password,
)
from .seed import load_master_data, reset_demo

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("invoice_agent")
settings = get_settings()
STATIC = ROOT / "static"
SAMPLES_DIR = ROOT / "data" / "samples"
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _manifest() -> list[dict]:
    return json.loads((SAMPLES_DIR / "manifest.json").read_text(encoding="utf-8"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.database_url.startswith("sqlite"):
        await create_all()  # Postgres schema is managed by Alembic migrations
    await load_master_data()
    log.info("Invoice agent ready (env=%s, extractor=%s)", settings.app_env, settings.extractor)
    yield


app = FastAPI(
    title="Invoice Agent",
    lifespan=lifespan,
    debug=False,
    docs_url=None if settings.is_prod else "/docs",
    redoc_url=None,
    openapi_url=None if settings.is_prod else "/openapi.json",
)
app.state.limiter = limiter
app.add_middleware(SlowAPIMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
# No CORSMiddleware on purpose: the UI is served from the same origin, so cross-origin calls are refused.
app.mount("/static", StaticFiles(directory=STATIC, html=False), name="static")


# ------------------------------------------------------------------ errors
def _wants_json(request: Request) -> bool:
    return request.url.path.startswith("/api/")


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    if _wants_json(request):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
    if exc.status_code == 404:
        return FileResponse(STATIC / "404.html", status_code=404)
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    return JSONResponse({"error": "Some of the submitted data is invalid. Check the form and try again."}, status_code=422)


@app.exception_handler(RateLimitExceeded)
async def rate_limited(request: Request, exc: RateLimitExceeded):
    return JSONResponse({"error": "Too many requests. Wait a minute and try again."}, status_code=429)


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    log.exception("Unhandled error on %s", request.url.path)
    return JSONResponse({"error": "Something went wrong on our side. Try again in a moment."}, status_code=500)


# ------------------------------------------------------------------ pages
def _page(name: str):
    async def handler():
        return FileResponse(STATIC / name)
    return handler


for path, page in (("/", "index.html"), ("/dashboard", "dashboard.html"), ("/data", "data.html"), ("/admin", "admin.html"), ("/rules", "rules.html")):
    app.add_api_route(path, _page(page), methods=["GET"], include_in_schema=False)


@app.get("/runs/{run_id}", include_in_schema=False)
async def run_page(run_id: str):
    if not UUID_RE.match(run_id):
        raise HTTPException(404)
    return FileResponse(STATIC / "index.html")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return FileResponse(STATIC / "favicon.svg", media_type="image/svg+xml")


@app.get("/robots.txt", include_in_schema=False)
async def robots():
    return FileResponse(STATIC / "robots.txt", media_type="text/plain")


# ------------------------------------------------------------------ API: meta
@app.get("/api/health")
@limiter.exempt
async def health():
    return {"ok": True}


@app.get("/api/config")
async def public_config():
    return {"extractor": get_extractor().name, "max_upload_mb": settings.max_upload_mb,
            "tolerance": f"±{settings.amount_tolerance_pct}% or {fmt_inr(settings.amount_tolerance_abs)}, whichever is lower",
            "contact": {k: getattr(settings, f"contact_{k}") for k in ("name", "email", "phone", "linkedin", "github")
                        if getattr(settings, f"contact_{k}")}}


@app.get("/api/samples")
async def samples():
    return [{k: s[k] for k in ("id", "title", "scenario", "expected")} for s in _manifest()]


# ------------------------------------------------------------------ API: runs
class SampleRun(BaseModel):
    sample_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")


@app.post("/api/runs/sample", status_code=201)
@limiter.limit(settings.rate_limit_runs)
async def run_sample(request: Request, body: SampleRun):
    sample = next((s for s in _manifest() if s["id"] == body.sample_id), None)  # allow-list, no paths from input
    if sample is None:
        raise HTTPException(404, "That sample doesn't exist. Pick one from the list.")
    data = (SAMPLES_DIR / sample["file"]).read_bytes()
    run_id = await pipeline.create_run(data, sample["file"], "sample", "application/pdf")
    return {"run_id": run_id}


@app.post("/api/runs/upload", status_code=201)
@limiter.limit(settings.rate_limit_runs)
async def run_upload(request: Request, file: UploadFile = File(...)):
    max_bytes = settings.max_upload_mb * 1024 * 1024
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > max_bytes + 64 * 1024:
        raise HTTPException(413, f"File is larger than {settings.max_upload_mb} MB. Compress it or upload a smaller scan.")
    data = await file.read(max_bytes + 1)
    name = safe_display_name(file.filename or "invoice")
    media_type = validate_upload(name, data)
    run_id = await pipeline.create_run(data, name, "upload", media_type)
    return {"run_id": run_id}


@app.get("/api/runs")
async def list_runs(decision: str | None = Query(None, pattern="^(APPROVE|HOLD|REJECT)$"),
                    q: str | None = Query(None, max_length=80), limit: int = Query(100, ge=1, le=500)):
    async with SessionLocal() as s:
        stmt = select(Run).order_by(Run.created_at.desc()).limit(limit)
        if decision:
            stmt = stmt.where(Run.decision == decision)
        if q:
            like = f"%{q}%"
            stmt = stmt.where(or_(Run.vendor_name.ilike(like), Run.invoice_number.ilike(like),
                                  Run.po_number.ilike(like), Run.filename.ilike(like)))
        runs = (await s.scalars(stmt)).all()
        rows = (await s.execute(select(Run.decision, func.count(), func.coalesce(func.sum(Run.total), 0),
                                       func.avg(Run.duration_ms)).group_by(Run.decision))).all()
    counts = {d: c for d, c, _, _ in rows}
    approved_value = next((Decimal(str(v)) for d, _, v, _ in rows if d == "APPROVE"), Decimal("0"))
    total_runs = sum(c for _, c, _, _ in rows)
    durations = [(a, c) for d, c, _, a in rows if a is not None and d is not None]
    avg_ms = int(sum(a * c for a, c in durations) / max(1, sum(c for _, c in durations))) if durations else None
    impact = await _impact_metrics()
    return {
        "kpis": {"total": total_runs, "approved": counts.get("APPROVE", 0), "held": counts.get("HOLD", 0),
                 "rejected": counts.get("REJECT", 0), "approved_value": str(approved_value), "avg_duration_ms": avg_ms,
                 **impact},
        "runs": [pipeline.run_summary(r) for r in runs],
    }


DUPLICATE_RULES = {"DUPLICATE_INVOICE", "DUPLICATE_FILE"}


async def _impact_metrics() -> dict:
    """Business view of all completed runs: how much needed no person, and money protected or waiting."""
    async with SessionLocal() as s:
        rows = (await s.execute(select(Run.decision, Run.total, Run.reasons).where(Run.decision.is_not(None)))).all()
    decided = len(rows)
    touchless = sum(1 for d, _, _ in rows if d in ("APPROVE", "REJECT"))
    dup_value = sum((t or Decimal("0")) for d, t, reasons in rows
                    if d == "REJECT" and any(r.get("rule") in DUPLICATE_RULES for r in (reasons or [])))
    held_value = sum((t or Decimal("0")) for d, t, _ in rows if d == "HOLD")
    return {"touchless_pct": round(100 * touchless / decided) if decided else None,
            "duplicate_value_stopped": str(dup_value), "held_value": str(held_value)}


async def _load_run(run_id: str) -> Run:
    if not UUID_RE.match(run_id):
        raise HTTPException(404, "Run not found.")
    async with SessionLocal() as s:
        run = await s.get(Run, run_id)
    if run is None:
        raise HTTPException(404, "Run not found. It may have been deleted.")
    return run


def _event_dict(e: StageEvent) -> dict:
    return {"type": "stage", "seq": e.seq, "stage": e.stage, "title": e.title, "status": e.status,
            "message": e.message, "detail": e.detail, "duration_ms": e.duration_ms}


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str):
    run = await _load_run(run_id)
    return {"run": pipeline.run_summary(run), "extraction": run.extraction, "events": [_event_dict(e) for e in run.events],
            "stages": [{"stage": k, "title": t} for k, t in pipeline.STAGES],
            "audit": await onboarding.audit_for_run(run_id),
            "can_onboard": onboarding.eligibility(run)[0]}


@app.get("/api/runs/{run_id}/stream")
@limiter.limit("30/minute")
async def stream_run(request: Request, run_id: str):
    if not UUID_RE.match(run_id):
        raise HTTPException(404, "Run not found.")
    queue = pipeline.bus.subscribe(run_id)  # subscribe first so nothing is missed between DB read and live stream
    run = await _load_run(run_id)

    async def gen():
        try:
            yield "retry: 3000\n\n"
            last = -1
            for e in run.events:
                ev = _event_dict(e)
                last = max(last, ev["seq"])
                yield f"data: {json.dumps(ev)}\n\n"
            if run.status != "running":
                yield f"data: {json.dumps({'type': 'done', 'run': pipeline.run_summary(run)})}\n\n"
                return
            deadline = asyncio.get_running_loop().time() + 300
            while asyncio.get_running_loop().time() < deadline:
                if await request.is_disconnected():
                    return
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                if ev["type"] == "stage" and ev["seq"] <= last:
                    continue
                last = max(last, ev.get("seq", last))
                yield f"data: {json.dumps(ev)}\n\n"
                if ev["type"] == "done":
                    return
        finally:
            pipeline.bus.unsubscribe(run_id, queue)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# ------------------------------------------------------------------ API: master data
@app.get("/api/master")
async def master_data():
    async with SessionLocal() as s:
        vendors = (await s.scalars(select(Vendor).order_by(Vendor.vendor_id))).all()
        pos = (await s.scalars(select(PurchaseOrder).order_by(PurchaseOrder.po_number))).all()
    names = {v.vendor_id: v.name for v in vendors}
    return {
        "vendors": [{"vendor_id": v.vendor_id, "name": v.name, "gstin": v.gstin, "status": v.status,
                     "onboarded_from_run": v.onboarded_from_run} for v in vendors],
        "purchase_orders": [{
            "po_number": p.po_number, "vendor_id": p.vendor_id, "vendor_name": names.get(p.vendor_id),
            "description": p.description, "status": p.status, "net_amount": str(p.net_amount),
            "billed_amount": str(p.billed_amount), "remaining": str(p.net_amount - p.billed_amount),
            "tax_rate_percent": str(p.tax_rate_percent), "created_from_run": p.created_from_run,
            "lines": [{"description": l.description, "quantity": str(l.quantity), "unit_price": str(l.unit_price)} for l in p.lines],
        } for p in pos],
    }


# ------------------------------------------------------------------ API: auth + admin
class Login(BaseModel):
    password: str = Field(min_length=1, max_length=256)


@app.post("/api/auth/login")
@limiter.limit(settings.rate_limit_login)
async def login(request: Request, body: Login):
    if not verify_password(body.password):
        await asyncio.sleep(0.5)
        raise HTTPException(401, "Incorrect password. Check it and try again.")
    csrf = new_csrf()
    response = JSONResponse({"admin": True, "csrf": csrf})
    issue_session(response, csrf)
    return response


@app.post("/api/auth/logout")
async def logout():
    response = JSONResponse({"admin": False})
    clear_session(response)
    return response


@app.get("/api/auth/me")
async def me(request: Request):
    sess = read_session(request)
    return {"admin": bool(sess), "csrf": sess.get("csrf") if sess else None}


class ResetBody(BaseModel):
    clear_runs: bool = False


@app.post("/api/admin/reset")
async def admin_reset(body: ResetBody, _admin: dict = Depends(require_admin)):
    await reset_demo(clear_runs=body.clear_runs)
    return {"ok": True, "message": "Demo data reset: PO balances restored and ledger emptied"
                                   + (", run history cleared." if body.clear_runs else ".")}


@app.get("/api/admin/runs/{run_id}/onboarding")
async def admin_onboarding_draft(run_id: str, _admin: dict = Depends(require_admin)):
    """Pre-filled vendor + PO proposal from the AI's reading. Nothing is saved."""
    run = await _load_run(run_id)
    return await onboarding.build_draft(run)


@app.post("/api/admin/runs/{run_id}/onboard", status_code=201)
@limiter.limit("20/minute")
async def admin_onboard(request: Request, run_id: str, body: onboarding.OnboardBody, _admin: dict = Depends(require_admin)):
    run = await _load_run(run_id)
    try:
        result = await onboarding.onboard(run, body, actor="admin")
    except onboarding.OnboardError as e:
        raise HTTPException(e.status, e.message) from e
    who = "Vendor " + result["vendor_id"] + " added and " if result["vendor_created"] else ""
    return {**result, "message": f"{who}PO {result['po_number']} created. Re-check the invoice to apply it."}


@app.post("/api/admin/runs/{run_id}/recheck", status_code=201)
@limiter.limit(settings.rate_limit_runs)
async def admin_recheck(request: Request, run_id: str, _admin: dict = Depends(require_admin)):
    run = await _load_run(run_id)
    if run.status == "running":
        raise HTTPException(409, "This run is still in progress. Wait for it to finish first.")
    if not run.extraction:
        raise HTTPException(409, "Nothing was read from this document, so it can't be re-checked. Upload it again.")
    new_id = await pipeline.create_recheck(run)
    return {"run_id": new_id}


@app.delete("/api/admin/runs/{run_id}")
async def admin_delete_run(run_id: str, _admin: dict = Depends(require_admin)):
    run = await _load_run(run_id)
    if run.status == "running":
        raise HTTPException(409, "This run is still in progress. Wait for it to finish, then delete it.")
    async with SessionLocal() as s:
        obj = await s.get(Run, run_id)
        await s.delete(obj)
        await s.commit()
    return {"ok": True, "message": "Run deleted."}
