"""Run every bundled sample through the pipeline in demo order and compare with the expected decision.

    python scripts/run_samples.py            # uses EXTRACTOR from env (.env)
    $env:EXTRACTOR="mock"; python scripts/run_samples.py   # offline
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import pipeline  # noqa: E402
from app.config import ROOT  # noqa: E402
from app.db import Run, SessionLocal, create_all  # noqa: E402
from app.seed import load_master_data, reset_demo  # noqa: E402


async def main() -> int:
    await create_all()
    await load_master_data()
    await reset_demo(clear_runs=False)
    manifest = json.loads((ROOT / "data" / "samples" / "manifest.json").read_text(encoding="utf-8"))
    failures = 0
    for s in manifest:
        data = (ROOT / "data" / "samples" / s["file"]).read_bytes()
        run_id = await pipeline.create_run(data, s["file"], "sample", "application/pdf")
        while pipeline._tasks:
            await asyncio.sleep(0.05)
        async with SessionLocal() as db:
            run = await db.get(Run, run_id)
        ok = run.decision == s["expected"]
        failures += not ok
        print(f"{'OK ' if ok else 'BAD'} {s['file']:<32} expected {s['expected']:<7} got {run.decision:<7} | {run.headline}")
        for r in run.reasons:
            print(f"      [{r['severity']}] {r['rule']}: {r['message']}")
    print(f"\n{len(manifest) - failures}/{len(manifest)} scenarios produced the expected decision.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
