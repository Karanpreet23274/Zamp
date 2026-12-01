import io
import json
from pathlib import Path

import pytest

from tests.conftest import ROOT, TEST_PASSWORD, wait_for_run

pytestmark = pytest.mark.anyio
MANIFEST = json.loads((ROOT / "data" / "samples" / "manifest.json").read_text(encoding="utf-8"))


async def test_all_demo_scenarios_in_order(client):
    for s in MANIFEST:
        r = await client.post("/api/runs/sample", json={"sample_id": s["id"]})
        assert r.status_code == 201, r.text
        data = await wait_for_run(client, r.json()["run_id"])
        assert data["run"]["decision"] == s["expected"], (s["id"], data["run"]["headline"])
        assert len([e for e in data["events"] if e["stage"]]) == 8  # every stage recorded for replay
    runs = (await client.get("/api/runs")).json()
    assert runs["kpis"]["total"] == len(MANIFEST)
    k = runs["kpis"]
    assert k["held"] == 2 and k["rejected"] == 2
    assert k["touchless_pct"] == round(100 * 7 / 9)            # approvals + rejections need no person
    assert k["duplicate_value_stopped"] == "106200.00"           # the INV-457 resubmission
    assert k["held_value"] == str(56640.00 + 27450.00) + "0"     # split-PO overbill + messy invoice
    held = (await client.get("/api/runs?decision=HOLD")).json()["runs"]
    assert sorted(r["vendor_name"] for r in held) == ["Brightline IT Services LLP", "Kaveri Packaging Industries"]


async def test_sse_stream_replays_finished_run(client):
    r = await client.post("/api/runs/sample", json={"sample_id": MANIFEST[0]["id"]})
    run_id = r.json()["run_id"]
    await wait_for_run(client, run_id)
    body = (await client.get(f"/api/runs/{run_id}/stream")).text
    events = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]
    assert events[-1]["type"] == "done" and events[-1]["run"]["decision"] == "APPROVE"
    assert [e["stage"] for e in events[:-1]][0] == "intake"


async def test_unknown_sample_and_path_traversal_rejected(client):
    assert (await client.post("/api/runs/sample", json={"sample_id": "nope"})).status_code == 404
    assert (await client.post("/api/runs/sample", json={"sample_id": "../../.env"})).status_code == 422


async def test_upload_rejects_fake_pdf_wrong_extension_and_oversize(client):
    fake = await client.post("/api/runs/upload", files={"file": ("invoice.pdf", b"MZ\x90\x00 not a pdf", "application/pdf")})
    assert fake.status_code == 400 and "Unsupported" in fake.json()["error"]
    mismatch = await client.post("/api/runs/upload", files={"file": ("invoice.png", b"%PDF-1.4 hello", "image/png")})
    assert mismatch.status_code == 400
    big = await client.post("/api/runs/upload", files={"file": ("big.pdf", b"%PDF-" + b"0" * (11 * 1024 * 1024), "application/pdf")})
    assert big.status_code == 413
    exe = await client.post("/api/runs/upload", files={"file": ("x.exe", b"MZ", "application/octet-stream")})
    assert exe.status_code == 400


async def test_upload_real_pdf_runs(client):
    data = (ROOT / "data" / "samples" / MANIFEST[0]["file"]).read_bytes()
    r = await client.post("/api/runs/upload", files={"file": ("../../etc/<b>evil</b>.pdf", data, "application/pdf")})
    assert r.status_code == 201
    run = (await wait_for_run(client, r.json()["run_id"]))["run"]
    assert run["decision"] == "APPROVE"
    assert "/" not in run["filename"] and "<" not in run["filename"]


async def test_admin_routes_require_session_and_csrf(client):
    assert (await client.post("/api/admin/reset", json={})).status_code == 401
    assert (await client.delete("/api/admin/runs/00000000-0000-0000-0000-000000000000")).status_code == 401
    bad = await client.post("/api/auth/login", json={"password": "wrong-password"})
    assert bad.status_code == 401
    good = await client.post("/api/auth/login", json={"password": TEST_PASSWORD})
    assert good.status_code == 200
    csrf = good.json()["csrf"]
    cookie = good.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert (await client.post("/api/admin/reset", json={})).status_code == 403  # session but no CSRF token
    ok = await client.post("/api/admin/reset", json={"clear_runs": True}, headers={"X-CSRF-Token": csrf})
    assert ok.status_code == 200
    me = (await client.get("/api/auth/me")).json()
    assert me["admin"] is True
    await client.post("/api/auth/logout")
    client.cookies.clear()
    assert (await client.get("/api/auth/me")).json()["admin"] is False


async def test_tampered_session_cookie_rejected(client):
    client.cookies.set("ia_session", "eyJhZG1pbiI6dHJ1ZX0.forged.signature")
    assert (await client.post("/api/admin/reset", json={}, headers={"X-CSRF-Token": "x"})).status_code == 401
    client.cookies.clear()


async def test_login_is_rate_limited(client):
    codes = [(await client.post("/api/auth/login", json={"password": "nope"})).status_code for _ in range(7)]
    assert codes[:5] == [401] * 5 and codes[-1] == 429


async def test_security_headers_and_no_debug_leak(client):
    r = await client.get("/")
    h = r.headers
    assert "default-src 'self'" in h["content-security-policy"] and "script-src 'self'" in h["content-security-policy"]
    assert h["x-frame-options"] == "DENY" and h["x-content-type-options"] == "nosniff"
    assert "referrer-policy" in h and "permissions-policy" in h
    assert "access-control-allow-origin" not in h
    api404 = await client.get("/api/runs/not-a-uuid")
    assert api404.status_code == 404 and api404.json() == {"error": "Run not found."}


async def test_html_404_page(client):
    r = await client.get("/definitely/not/here")
    assert r.status_code == 404 and "Page not found" in r.text


async def test_master_data_and_po_balance_updates(client):
    r = await client.post("/api/runs/sample", json={"sample_id": "02_split_a_brightline"})
    await wait_for_run(client, r.json()["run_id"])
    pos = {p["po_number"]: p for p in (await client.get("/api/master")).json()["purchase_orders"]}
    assert pos["PO-1002"]["billed_amount"] == "60000.00" and pos["PO-1002"]["remaining"] == "40000.00"


def test_frontend_never_uses_innerhtml():
    for js in (ROOT / "static").glob("*.js"):
        text = js.read_text(encoding="utf-8")
        assert "innerHTML" not in text and "outerHTML" not in text and "eval(" not in text, js.name


def test_no_inline_scripts_or_styles_in_html():
    for page in (ROOT / "static").glob("*.html"):
        text = page.read_text(encoding="utf-8")
        assert "<script>" not in text and " style=" not in text and "onclick=" not in text, page.name


async def test_login_rate_limit_cannot_be_bypassed_with_forged_forwarded_for(client):
    # Reproduce production: uvicorn runs with --proxy-headers --forwarded-allow-ips='*', which sets the
    # socket client to the (client-controlled) left-most X-Forwarded-For entry.
    import httpx
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    from app.main import app

    proxied = ProxyHeadersMiddleware(app, trusted_hosts="*")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=proxied), base_url="http://testserver") as c:
        codes = []
        for i in range(7):  # attacker invents a new left-most IP each time; the CDN header stays real
            headers = {"X-Forwarded-For": f"203.0.113.{i}, 198.51.100.7", "CF-Connecting-IP": "198.51.100.7"}
            r = await c.post("/api/auth/login", json={"password": "nope"}, headers=headers)
            codes.append(r.status_code)
    assert codes[:5] == [401] * 5 and codes[-1] == 429


def test_client_ip_prefers_cdn_header_then_rightmost_forwarded_for():
    from starlette.requests import Request

    from app.security import client_ip

    def req(headers):
        scope = {"type": "http", "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
                 "client": ("10.0.0.9", 1234), "method": "GET", "path": "/"}
        return Request(scope)

    assert client_ip(req({"CF-Connecting-IP": "198.51.100.7", "X-Forwarded-For": "1.2.3.4"})) == "198.51.100.7"
    assert client_ip(req({"X-Forwarded-For": "1.2.3.4, 198.51.100.8"})) == "198.51.100.8"  # right-most
    assert client_ip(req({"CF-Connecting-IP": "not-an-ip"})) == "10.0.0.9"                  # invalid ignored
    assert client_ip(req({})) == "10.0.0.9"
