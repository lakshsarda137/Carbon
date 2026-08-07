#!/usr/bin/env python3
"""Wide corpus sweep: integrity, cost, and whether banding fabricates tables.

SR-3 says a missed table is an inconvenience and a fabricated one misrepresents
the document. Reading filled bands as rows is new positive evidence, so the
question that matters is how often it fires and on what.

    python3 sweep.py            # drive
    python3 sweep.py plain      # with banding off (used by the driver)
"""
from __future__ import annotations

import glob
import json
import random
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import fitz

from switch.capture import Capture
from switch.evidence import PageIndex, order_variants
from switch.pipeline import process

LIMIT = int(sys.argv[2]) if len(sys.argv) > 2 else 160


def sweep() -> dict:
    random.seed(11)
    files = sorted(glob.glob(str(Path.home() / "Downloads" / "*.pdf")))
    random.shuffle(files)
    files = files[:LIMIT]

    pages = 0
    failures: list[str] = []
    errors: list[str] = []
    slow: list[str] = []
    glyphs: list[str] = []
    tables: dict[str, int] = {}
    worst = 0.0
    total = 0.0

    for path in files:
        try:
            doc = fitz.open(path)
        except Exception:
            continue
        for pageno in range(min(doc.page_count, 2)):
            key = f"{Path(path).name}#{pageno}"
            try:
                index = PageIndex(order_variants(doc, pageno)[0])
                if len(index.raw) < 120:
                    continue
                started = time.monotonic()
                r = process(
                    Capture(
                        text=index.raw,
                        document=Path(path),
                        app_name="Preview",
                        layers=["document", "accessibility"],
                    )
                )
                elapsed = time.monotonic() - started
                pages += 1
                total += elapsed
                worst = max(worst, elapsed)
                if not r.integrity_ok:
                    failures.append(key)
                if elapsed >= 1.0:
                    slow.append(f"{key} {elapsed*1000:.0f}ms")
                blob = r.rendered.html + r.rendered.text
                if any(0xE000 <= ord(c) <= 0xF8FF for c in blob):
                    glyphs.append(key)
                if r.tables:
                    tables[key] = r.tables
            except Exception as exc:
                errors.append(f"{key}: {exc!r}")
    return {
        "pages": pages,
        "failures": failures,
        "errors": errors,
        "slow": slow,
        "glyphs": glyphs,
        "tables": tables,
        "worst_ms": worst * 1000,
        "mean_ms": (total / pages * 1000) if pages else 0,
    }


def main() -> int:
    now = sweep()
    before = json.loads(
        subprocess.run(
            [sys.executable, __file__, "plain", str(LIMIT)],
            capture_output=True, text=True, check=True,
        ).stdout
    )

    print(f"{now['pages']} pages")
    print(f"  integrity failures : {len(now['failures'])} {now['failures'][:6]}")
    print(f"  errors             : {len(now['errors'])} {now['errors'][:4]}")
    print(f"  unrenderable glyphs: {len(now['glyphs'])} {now['glyphs'][:6]}")
    print(f"  over 1s            : {len(now['slow'])} {now['slow'][:4]}")
    print(f"  mean {now['mean_ms']:.0f}ms, worst {now['worst_ms']:.0f}ms")
    print()

    gained = {
        k: (before["tables"].get(k, 0), v)
        for k, v in now["tables"].items()
        if v != before["tables"].get(k, 0)
    }
    print(f"pages whose table count changed when banding was enabled: {len(gained)}")
    for k, (was, is_) in sorted(gained.items()):
        print(f"    {k}: {was} -> {is_}")
    lost = {k: v for k, v in before["tables"].items() if k not in now["tables"]}
    if lost:
        print(f"  pages that LOST all tables: {lost}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "plain":
        from switch import evidence

        evidence.find_bands = lambda backdrop, base: []
        print(json.dumps(sweep()))
    else:
        sys.exit(main())
