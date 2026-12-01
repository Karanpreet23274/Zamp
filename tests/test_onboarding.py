"""Human-confirmed onboarding: unknown vendor -> admin onboards vendor + PO -> re-check approves -> re-upload is a duplicate."""
import copy
import hashlib
import json

import pytest

from tests.conftest import ROOT, TEST_PASSWORD, wait_for_run

pytestmark = pytest.mark.anyio
MANIFEST = json.loads((ROOT / "data" / "samples" / "manifest.json").read_text(encoding="utf-8"))
BASE_PDF = (ROOT / "data" / "samples" / MANIFEST[0]["file"]).read_bytes()


def real_invoice(tag: str, *, po_reference=None, vendor="Trident Office Furniture Pvt Ltd", gstin="27AAJCT4455L1Z3"):
    """A 'real' invoice from a supplier that isn't in the vendor master; the mock reader learns its fields."""
    from app.extract import MockExtractor

    data = BASE_PDF + f"\n% {tag}\n".encode()
    truth = copy.deepcopy(MANIFEST[0]["ground_truth"])
    truth.update(vendor_name=vendor, vendor_gstin=gstin, invoice_number=f"TOF/{tag}", po_reference=po_reference,
                 line_items=[{"description": "Ergonomic office chair", "quantity": 10, "unit_price": 6500, "amount": 65000}],
                 subtotal=65000, tax_amount=11700, tax_rate_percent=18, total=76700, prices_include_tax=False)
    MockExtractor._truth()[hashlib.sha256(data).hexdigest()] = truth
    return data


async def upload(client, data, name="real-invoice.pdf"):
    r = await client.post("/api/runs/upload", files={"file": (name, data, "application/pdf")})
    assert r.status_code == 201, r.text
    return (await wait_for_run(client, r.json()["run_id"]))


async def login(client) -> dict:
    r = await client.post("/api/auth/login", json={"password": TEST_PASSWORD})
    assert r.status_code == 200
    return {"X-CSRF-Token": r.json()["csrf"]}


def form_from(draft: dict) -> dict:
    v, po = draft["vendor"], draft["po"]
    return {"vendor_name": v["name"], "gstin": v["gstin"], "po_number": po["po_number"], "po_description": po["description"],
            "tax_rate_percent": po["tax_rate_percent"], "lines": po["lines"]}


async def test_unknown_vendor_onboard_recheck_then_duplicate(client):
    data = real_invoice("A1")
    first = await upload(client, data)
    assert first["run"]["decision"] == "REJECT"
    assert any(r["rule"] == "VENDOR_UNKNOWN" for r in first["run"]["reasons"])
    assert first["can_onboard"] is True and first["audit"] == []
    run_id = first["run"]["id"]

    csrf = await login(client)
    draft = (await client.get(f"/api/admin/runs/{run_id}/onboarding")).json()
    assert draft["eligible"] and draft["vendor"]["exists"] is False
    assert draft["vendor"]["name"] == "Trident Office Furniture Pvt Ltd" and draft["vendor"]["gstin"] == "27AAJCT4455L1Z3"
    assert draft["po"]["lines"] == [{"description": "Ergonomic office chair", "quantity": "10.00", "unit_price": "6500.00"}]

    r = await client.post(f"/api/admin/runs/{run_id}/onboard", json=form_from(draft), headers=csrf)
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["vendor_created"] and created["net_amount"] == "65000.00"

    r = await client.post(f"/api/admin/runs/{run_id}/recheck", headers=csrf)
    assert r.status_code == 201
    again = await wait_for_run(client, r.json()["run_id"])
    assert again["run"]["decision"] == "APPROVE", again["run"]["headline"]
    assert again["run"]["parent_run_id"] == run_id and again["run"]["source"] == "recheck"
    extract = next(e for e in again["events"] if e["stage"] == "extract")
    assert "no new AI call" in extract["message"]

    audit = (await client.get(f"/api/runs/{run_id}")).json()["audit"]
    assert [a["action"] for a in audit] == ["vendor.onboarded", "po.created"] and audit[0]["actor"] == "admin"
    master = (await client.get("/api/master")).json()
    vendor = next(v for v in master["vendors"] if v["vendor_id"] == created["vendor_id"])
    assert vendor["onboarded_from_run"] == run_id

    # The same document sent again must not be paid twice.
    dup = await upload(client, data)
    assert dup["run"]["decision"] == "REJECT" and dup["run"]["reasons"][0]["rule"] == "DUPLICATE_FILE"


async def test_onboarding_requires_admin_and_csrf(client):
    first = await upload(client, real_invoice("B1"))
    run_id = first["run"]["id"]
    body = {"vendor_name": "X Co", "po_number": "PO-7001", "po_description": "Test", "tax_rate_percent": "18",
            "lines": [{"description": "a", "quantity": "1", "unit_price": "1"}]}
    assert (await client.get(f"/api/admin/runs/{run_id}/onboarding")).status_code == 401
    assert (await client.post(f"/api/admin/runs/{run_id}/onboard", json=body)).status_code == 401
    assert (await client.post(f"/api/admin/runs/{run_id}/recheck")).status_code == 401
    await login(client)
    assert (await client.post(f"/api/admin/runs/{run_id}/onboard", json=body)).status_code == 403  # no CSRF token
    assert (await client.post(f"/api/admin/runs/{run_id}/recheck")).status_code == 403


async def test_blocked_vendor_and_duplicates_cannot_be_onboarded(client):
    blocked = next(s for s in MANIFEST if s["id"] == "08_blocked_zenith")
    r = await client.post("/api/runs/sample", json={"sample_id": blocked["id"]})
    run = await wait_for_run(client, r.json()["run_id"])
    assert run["can_onboard"] is False
    csrf = await login(client)
    draft = (await client.get(f"/api/admin/runs/{run['run']['id']}/onboarding")).json()
    assert draft["eligible"] is False and "Only an unknown vendor" in draft["reason"]
    body = {"vendor_name": "Zenith", "po_number": "PO-7002", "po_description": "Try", "tax_rate_percent": "18",
            "lines": [{"description": "a", "quantity": "1", "unit_price": "1"}]}
    r = await client.post(f"/api/admin/runs/{run['run']['id']}/onboard", json=body, headers=csrf)
    assert r.status_code == 409


async def test_onboarding_input_is_validated(client):
    first = await upload(client, real_invoice("C1"))
    run_id = first["run"]["id"]
    csrf = await login(client)
    draft = (await client.get(f"/api/admin/runs/{run_id}/onboarding")).json()
    bad_gstin = {**form_from(draft), "gstin": "NOT-A-GSTIN"}
    assert (await client.post(f"/api/admin/runs/{run_id}/onboard", json=bad_gstin, headers=csrf)).status_code == 422
    negative = {**form_from(draft), "lines": [{"description": "x", "quantity": "-1", "unit_price": "10"}]}
    assert (await client.post(f"/api/admin/runs/{run_id}/onboard", json=negative, headers=csrf)).status_code == 422
    taken = {**form_from(draft), "po_number": "PO-1001"}  # already exists in master data
    r = await client.post(f"/api/admin/runs/{run_id}/onboard", json=taken, headers=csrf)
    assert r.status_code == 409 and "already exists" in r.json()["error"]


async def test_quoted_po_number_must_be_used(client):
    first = await upload(client, real_invoice("D1", po_reference="TOF-PO-55"))
    run_id = first["run"]["id"]
    assert any(r["rule"] == "PO_NOT_FOUND" for r in first["run"]["reasons"])
    csrf = await login(client)
    draft = (await client.get(f"/api/admin/runs/{run_id}/onboarding")).json()
    assert draft["po"]["po_number"] == "TOF-PO-55" and draft["po"]["uses_invoice_reference"] is True
    wrong = {**form_from(draft), "po_number": "PO-7003"}
    r = await client.post(f"/api/admin/runs/{run_id}/onboard", json=wrong, headers=csrf)
    assert r.status_code == 400 and "TOF-PO-55" in r.json()["error"]
    assert (await client.post(f"/api/admin/runs/{run_id}/onboard", json=form_from(draft), headers=csrf)).status_code == 201
    r = await client.post(f"/api/admin/runs/{run_id}/recheck", headers=csrf)
    again = await wait_for_run(client, r.json()["run_id"])
    assert again["run"]["decision"] == "APPROVE" and again["run"]["po_number"] == "TOF-PO-55"
