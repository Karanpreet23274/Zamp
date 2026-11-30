"""Automated UI checks against a running server (default http://localhost:8000).

For each page x viewport: screenshot, horizontal-overflow check, console errors (incl. CSP violations),
title + meta description present. Also crawls internal links and checks they don't 404.

    python scripts/ui_check.py [base_url]
"""
from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import urljoin, urlparse

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
OUT = Path(__file__).resolve().parents[1] / "screenshots"
VIEWPORTS = {"mobile": (375, 812), "tablet": (768, 1024), "desktop": (1280, 800)}


def main() -> int:
    OUT.mkdir(exist_ok=True)
    problems: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context()
        page = ctx.new_page()
        page.goto(f"{BASE}/dashboard")
        page.wait_for_load_state("networkidle")
        run_links = page.locator("a.row-link").evaluate_all("els => els.map(e => e.getAttribute('href'))")
        pages = ["/", "/dashboard", "/data", "/admin", "/this-page-does-not-exist"] + run_links[:1]

        links: set[str] = set()
        for vname, (w, h) in VIEWPORTS.items():
            ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=vname == "mobile",
                                      has_touch=vname == "mobile")
            for path in pages:
                pg = ctx.new_page()
                errors: list[str] = []
                pg.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
                pg.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
                resp = pg.goto(BASE + path)
                pg.wait_for_load_state("networkidle")
                pg.wait_for_timeout(300)
                name = (path.strip("/").replace("/", "_") or "home")[:40]
                pg.screenshot(path=str(OUT / f"{vname}_{name}.png"), full_page=True)
                overflow = pg.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                if overflow > 0:
                    problems.append(f"[{vname}] {path}: horizontal overflow {overflow}px")
                expected_status = 404 if "does-not-exist" in path else 200
                if resp is None or resp.status != expected_status:
                    problems.append(f"[{vname}] {path}: HTTP {resp.status if resp else '?'} (expected {expected_status})")
                if not pg.title():
                    problems.append(f"[{vname}] {path}: missing <title>")
                if pg.locator('meta[name="description"]').count() == 0:
                    problems.append(f"[{vname}] {path}: missing meta description")
                for e in errors:
                    if "404" in e and "does-not-exist" in path:
                        continue
                    problems.append(f"[{vname}] {path}: console error: {e[:160]}")
                for href in pg.locator("a[href]").evaluate_all("els => els.map(e => e.getAttribute('href'))"):
                    if href.startswith("#"):
                        continue
                    full = urljoin(BASE + path, href)
                    if urlparse(full).netloc == urlparse(BASE).netloc:
                        links.add(full.split("#")[0])
                if vname == "mobile" and path == "/":
                    pg.click(".menu-btn")
                    if not pg.locator("#site-nav").is_visible():
                        problems.append("[mobile] menu button does not open the nav")
                    pg.screenshot(path=str(OUT / "mobile_menu_open.png"))
                pg.close()
            ctx.close()

        req = p.request.new_context()
        for link in sorted(links):
            r = req.get(link)
            if r.status >= 400:
                problems.append(f"Broken link: {link} -> {r.status}")
        browser.close()

    print(f"Checked {len(pages)} pages x {len(VIEWPORTS)} viewports, {len(links)} internal links. Screenshots in {OUT}")
    for pr in problems:
        print("PROBLEM:", pr)
    print("OK - no problems found." if not problems else f"{len(problems)} problem(s).")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
