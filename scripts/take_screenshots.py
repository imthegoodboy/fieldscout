"""Capture README screenshots from the running app, with personal data blurred.

    fieldscout web --no-open      # in another terminal
    python scripts/take_screenshots.py --run 3
"""
from __future__ import annotations

import argparse
import time
from pathlib import Path

from dotenv import dotenv_values
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
BLUR = """
#prospectTable td:nth-child(4) > :not(.stamp), #prospectTable td:nth-child(4),
.person-name, .person .biz-sub, .person a, .facts dt:nth-of-type(6) + dd, .facts dt:nth-of-type(7) + dd,
#outreachTable td:nth-child(6), .msg-tools span, .mode { filter: blur(5px); }
#prospectTable td:nth-child(4) .stamp { filter: none; }
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", type=int, required=True)
    ap.add_argument("--base", default="http://127.0.0.1:8765")
    ap.add_argument("--out", default=str(ROOT / "docs" / "screenshots"))
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    pw_value = dotenv_values(ROOT / ".env").get("APP_PASSWORD") or ""

    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
        p = ctx.new_page()
        p.goto(f"{args.base}/about"); p.wait_for_load_state("networkidle"); time.sleep(1.5)
        p.screenshot(path=str(out / "landing.png"))
        p.goto(f"{args.base}/login")
        if p.locator("#pw").count():
            p.fill("#pw", pw_value); p.click("button[type=submit]"); p.wait_for_load_state("networkidle")
        p.goto(f"{args.base}/#run={args.run}"); p.wait_for_load_state("networkidle"); time.sleep(2.5)
        p.add_style_tag(content=BLUR)
        p.screenshot(path=str(out / "run.png"))
        p.evaluate("document.querySelector('.tabs').scrollIntoView()"); time.sleep(0.8)
        p.screenshot(path=str(out / "prospects.png"))
        p.locator("#prospectTable tbody tr").first.click(); time.sleep(2)
        p.add_style_tag(content=BLUR)
        p.screenshot(path=str(out / "drawer.png"))
        p.keyboard.press("Escape"); time.sleep(0.4)
        p.click("#tab-outreach"); time.sleep(2)
        p.add_style_tag(content=BLUR)
        p.screenshot(path=str(out / "outreach.png"))
        b.close()
    print("saved to", out)


if __name__ == "__main__":
    main()
