"""Render every diagram in index.html to a PNG: python render.py <out_dir> [scale]."""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

here = Path(__file__).resolve().parent
out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
with sync_playwright() as p:
    b = p.chromium.launch()
    scale = float(sys.argv[2]) if len(sys.argv) > 2 else 1.5
    pg = b.new_page(device_scale_factor=scale, viewport={"width": 2000, "height": 1200})
    pg.on("console", lambda m: print("console:", m.text))
    pg.on("pageerror", lambda e: print("ERROR:", e))
    pg.goto((here / "index.html").as_uri())
    pg.wait_for_function("window.DONE === true", timeout=20000)
    for name in pg.eval_on_selector_all("svg[id]", "els => els.map(e => e.id)"):
        pg.locator(f"#{name}").screenshot(path=str(out / f"{name}.png"))
        print("saved", name)
    b.close()
