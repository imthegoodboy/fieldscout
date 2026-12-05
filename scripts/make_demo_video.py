"""Record a narrated product demo of FieldScout (Windows).

    python scripts/make_demo_video.py --run 3                       # app must be running: fieldscout web --no-open
    python scripts/make_demo_video.py --run 3 --no-send             # skip the real (test-mode) email send

What it does: speaks each scene with the built-in Windows voice (System.Speech), drives the real web app with
Playwright while recording the screen, shows subtitles on the page, then muxes video + narration into an MP4 with
the ffmpeg binary from `imageio-ffmpeg`. Requires: pip install imageio-ffmpeg; playwright install chromium.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import dotenv_values  # noqa: E402

W, H = 1280, 720

SCENES = [
    ("intro", "This is FieldScout, an AI business development agent built for Human Archive. Human Archive films skilled, "
              "hands-on work from the worker's point of view, so it needs workshops, labs and factories that will say yes "
              "to a short, paid filming visit. Give FieldScout an industry and a city, and it returns a ranked list of real "
              "businesses, the right person to contact at each one, and the first messages, ready to send."),
    ("trust", "The most important rule is that nothing is invented. The language model never answers from memory. It only "
              "picks facts out of pages the agent actually fetched, and plain code checks every pick. A name must appear on "
              "its source page, a branch count must match its quote word for word, and any business without independent "
              "proof is rejected."),
    ("sequence", "Outreach runs as a sequence: an opening email and a LinkedIn note on day zero, then follow-ups on days "
                 "three, six and ten. It stops the moment someone replies, says no, or an email bounces."),
    ("start", "Inside the app, a run is one sentence: find this industry, in this city, top fifty. Any industry works. "
              "If there is no targeting profile for it yet, the agent drafts one and saves it for review."),
    ("ticket", "Here is the real run for Repair and Servicing in Delhi N C R. Discover runs dozens of web searches, reads "
               "top ten list articles, and pulls mapped workshops from OpenStreetMap. Research opens each website and "
               "searches LinkedIn for the owner. Qualify scores the fit and rejects anything it cannot verify. Then it "
               "ranks, writes the messages, and exports the sheet."),
    ("activity", "The activity log records every step as it happened, so a run can be audited, stopped, and resumed."),
    ("prospects", "And this is the result: businesses ranked from the one to call first. Each row shows the type of business, "
                  "its sites and estimated hands-on workers, the person to contact, the best first channel, a priority and "
                  "a score. Green stamps mean the business or the person was verified against a source. Amber means a person "
                  "still needs a manual check."),
    ("drawer", "Opening a business shows why the agent trusts it: the checks it passed, every source link, the people it "
               "found and where it found them, and the work we could record there. Below is the full message sequence, "
               "written for this business."),
    ("edit", "Every message can be edited before it is sent. Saving an edit marks the row as edited by hand, and the "
             "checked by you box records that a person confirmed it. Both carry through to the Google Sheet."),
    ("send", "Now let's send. Test mode is on, so every email goes to my own test inbox instead of the business. I start "
             "the sequence for the top business. The email goes out through Gmail using Composio, and the follow-ups are "
             "scheduled automatically."),
    ("board", "The outreach board shows what was sent, to whom and when, and keeps the intended recipient on record. "
              "LinkedIn notes are sent from your own logged in browser at a human pace, with daily limits, so the account "
              "stays safe."),
    ("export", "Finally, export. One click writes the Google Sheet with every column from the brief, plus XLSX and CSV."),
    ("outro", "Everything also works from the command line, and every industry, city, scoring weight and message rule lives "
              "in plain configuration files, so anyone can run it for a new industry without touching code. FieldScout is "
              "open source on GitHub. Thanks for watching."),
]

INIT_JS = r"""
(() => {
  const css = `
    #__cap{position:fixed;left:50%;bottom:22px;transform:translateX(-50%);z-index:2147483647;max-width:1080px;width:max-content;
      background:rgba(23,33,44,.94);color:#F6F8F9;font:500 19px/1.45 Archivo,Arial,sans-serif;padding:10px 18px;border-radius:8px;
      box-shadow:0 8px 30px rgba(0,0,0,.25);text-align:center;transition:opacity .25s}
    #__hl{position:absolute;z-index:2147483646;border:4px solid #F4C21B;border-radius:6px;pointer-events:none;
      box-shadow:0 0 0 9999px rgba(23,33,44,.18);transition:all .45s ease;opacity:0}
    #__cursor{position:fixed;z-index:2147483647;width:18px;height:18px;border-radius:50%;background:rgba(244,194,27,.9);
      border:2px solid #17212C;pointer-events:none;transform:translate(-50%,-50%);transition:left .35s ease,top .35s ease;left:-40px;top:-40px}`;
  const add = () => {
    if (document.getElementById("__cap")) return;
    const st = document.createElement("style"); st.textContent = css; document.head.appendChild(st);
    for (const id of ["__cap", "__hl", "__cursor"]) { const d = document.createElement("div"); d.id = id; document.body.appendChild(d); }
    document.getElementById("__cap").style.opacity = 0;
  };
  window.__cap = (t) => { add(); const c = document.getElementById("__cap"); c.textContent = t; c.style.opacity = t ? 1 : 0; };
  window.__hl = (sel, pad = 6) => {
    add(); const h = document.getElementById("__hl"); const el = sel && document.querySelector(sel);
    if (!el) { h.style.opacity = 0; return; }
    const r = el.getBoundingClientRect();
    Object.assign(h.style, {left: (r.left + scrollX - pad) + "px", top: (r.top + scrollY - pad) + "px",
      width: (r.width + 2 * pad) + "px", height: (r.height + 2 * pad) + "px", opacity: 1});
  };
  window.__cursor = (x, y) => { add(); const c = document.getElementById("__cursor"); c.style.left = x + "px"; c.style.top = y + "px"; };
  document.addEventListener("DOMContentLoaded", add);
})();
"""


# ------------------------------------------------------------------ narration
def tts(text: str, out: Path, voice: str) -> float:
    ps = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          f"$s.SelectVoice('{voice}'); $s.Rate = 0; $s.SetOutputToWaveFile('{out}'); "
          f"$s.Speak([IO.File]::ReadAllText('{out.with_suffix('.txt')}')); $s.Dispose()")
    out.with_suffix(".txt").write_text(text, encoding="utf-8")
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], check=True, capture_output=True)
    with wave.open(str(out)) as w:
        return w.getnframes() / float(w.getframerate())


# ------------------------------------------------------------------ helpers used by scenes
class Tour:
    def __init__(self, page, base: str, run_id: int, send: bool):
        self.p, self.base, self.run_id, self.send = page, base, run_id, send

    def cap(self, text: str) -> None:
        self.p.evaluate("t => window.__cap && window.__cap(t)", text)

    def hl(self, sel: str | None) -> None:
        self.p.evaluate("s => window.__hl && window.__hl(s)", sel)

    def point(self, sel: str) -> None:
        box = self.p.locator(sel).first.bounding_box()
        if box:
            self.p.evaluate("([x,y]) => window.__cursor && window.__cursor(x,y)", [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2])
            time.sleep(0.4)

    def click(self, sel: str) -> None:
        self.point(sel)
        self.p.locator(sel).first.click()

    def scroll_to(self, sel: str, block: str = "start") -> None:
        self.p.evaluate("([s,b]) => document.querySelector(s)?.scrollIntoView({behavior:'smooth', block:b})", [sel, block])
        time.sleep(1.2)

    def smooth_scroll(self, dy: int, steps: int = 12, pause: float = 0.12, target: str = "window") -> None:
        for _ in range(steps):
            if target == "window":
                self.p.mouse.wheel(0, dy / steps)
            else:
                self.p.evaluate("([s,d]) => document.querySelector(s).scrollBy(0,d)", [target, dy / steps])
            time.sleep(pause)


def scene_actions(t: Tour) -> dict:
    p = t.p

    def intro():
        p.goto(f"{t.base}/about"); p.wait_for_load_state("networkidle"); time.sleep(1.0)
        t.hl(".hero-title"); time.sleep(6); t.hl(".hero-ticket"); time.sleep(6)
        t.scroll_to(".specimen", "center"); t.hl(".specimen")

    def trust():
        t.scroll_to(".block-split", "center"); t.hl(".rules"); time.sleep(3)

    def sequence():
        t.scroll_to(".timeline", "center"); t.hl(".timeline"); time.sleep(5)
        t.scroll_to("#numbers", "center"); t.hl("#numList")

    def start():
        t.hl(None)
        p.goto(f"{t.base}/login"); time.sleep(0.6)
        pw = p.locator("#pw")
        if pw.count():
            t.point("#pw"); pw.type(os.environ.get("_DEMO_PW", ""), delay=40); time.sleep(0.3); p.locator("button[type=submit]").click()
        p.wait_for_load_state("networkidle"); time.sleep(1.2)
        t.hl("#newRunForm")
        t.click("#industryInput"); p.locator("#industryInput").fill(""); p.locator("#industryInput").type("Scientific Labs", delay=55)
        t.click("#cityInput"); p.locator("#cityInput").fill(""); p.locator("#cityInput").type("Hyderabad", delay=55)
        time.sleep(1.0); t.point("#startBtn"); time.sleep(1.2)
        p.locator("#industryInput").fill(""); p.locator("#cityInput").fill("")

    def ticket():
        p.goto(f"{t.base}/#run={t.run_id}"); p.wait_for_load_state("networkidle"); time.sleep(1.5)
        p.evaluate("() => window.__cursor && window.__cursor(-40, -40)")
        t.hl(".ticket"); time.sleep(2.0)
        for i in range(1, 8):
            t.hl(f".stage:nth-child({i})"); time.sleep(2.6)

    def activity():
        t.hl(None); t.click("#tab-activity"); time.sleep(1.0); t.hl("#panel-activity")
        t.smooth_scroll(900, 10, 0.15, "#log")

    def prospects():
        t.hl(None); t.click("#tab-prospects"); time.sleep(1.2)
        t.scroll_to(".tabs", "start"); t.hl("#prospectTable thead"); time.sleep(4)
        t.hl("#prospectTable tbody tr:nth-child(1)"); time.sleep(4)
        t.hl("#prospectTable tbody tr:nth-child(1) td:nth-child(4)"); time.sleep(3)
        t.hl(None); t.smooth_scroll(1400, 20, 0.2)
        t.smooth_scroll(-1400, 8, 0.1)

    def drawer():
        t.click("#prospectTable tbody tr:nth-child(1)"); time.sleep(1.5)
        t.hl(".drawer"); time.sleep(3)
        t.hl(None); t.smooth_scroll(450, 10, 0.25, "#drawer"); time.sleep(2.5)
        t.smooth_scroll(500, 10, 0.25, "#drawer"); time.sleep(2.5)
        t.smooth_scroll(700, 10, 0.25, "#drawer")

    def edit():
        box = p.locator(".msg textarea").first
        box.scroll_into_view_if_needed(); time.sleep(0.6)
        t.point(".msg textarea"); box.click(); p.keyboard.press("Control+End")
        p.keyboard.type("\n\nHappy to work around your busiest hours.", delay=35); time.sleep(0.5)
        t.click("[data-save]"); time.sleep(1.5)
        cb = p.locator(".drawer input[data-check]").first
        cb.scroll_into_view_if_needed(); t.point(".drawer input[data-check]")  # point only: ticking is the reviewer's job
        time.sleep(1.5)

    def send():
        p.keyboard.press("Escape"); time.sleep(0.5)
        t.click("#tab-outreach"); time.sleep(1.0); t.hl("#outreachForm")
        p.locator("#outreachTop").fill("1"); time.sleep(0.4)
        li = p.locator("#outreachForm input[value=linkedin]")
        if li.is_checked():
            t.point("#outreachForm input[value=linkedin]"); li.click()
        time.sleep(0.8)
        if t.send:
            t.click("#outreachForm button[type=submit]")
        time.sleep(7)

    def board():
        t.hl(None); p.evaluate("() => window.renderOutreach && 0"); t.click("#tab-prospects"); time.sleep(0.5)
        t.click("#tab-outreach"); time.sleep(1.2); t.scroll_to("#outreachForm", "start"); t.hl("#outreachTable"); time.sleep(4)
        t.click("#tab-activity"); time.sleep(1.0); t.smooth_scroll(5000, 6, 0.1, "#log"); t.hl("#panel-activity"); time.sleep(3)
        t.click("#tab-outreach"); time.sleep(1.0); t.scroll_to("#outreachForm", "start"); t.hl("#outreachTable")

    def export():
        t.hl(".tabs-tools"); time.sleep(1.5); t.point("#sheetBtn"); time.sleep(2.0); t.point("#dlXlsx")

    def outro():
        t.hl(None)
        css = f"{t.base}/static/app.css"
        p.set_content(f"""<!doctype html><html><head><link rel=stylesheet href="https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@62..125,300..900&display=swap">
          <link rel=stylesheet href="{css}"><style>
          body{{padding:56px 72px}} h1{{font-size:54px;font-weight:900;font-variation-settings:'wdth' 125;margin:0 0 8px;line-height:1}}
          p{{color:#596673;font-size:20px;max-width:60ch}} pre{{background:#17212C;color:#E4E8EC;padding:20px 24px;border-radius:8px;font-size:18px;line-height:1.7}}
          .row{{display:grid;grid-template-columns:1.2fr 1fr;gap:28px;margin-top:22px}} li{{margin:.35rem 0;font-size:18px}}
          </style></head><body>
          <h1>FieldScout</h1><p>Open source. One command per step. Everything specific lives in config.</p>
          <div class=row><pre>fieldscout run "Repair and Servicing" "Delhi NCR"
fieldscout show 3
fieldscout outreach 3 --top 10
fieldscout followup        # daily
fieldscout export 3 --sheets
fieldscout web</pre>
          <ul><li><b>config/industries/</b> seven industries, add your own</li><li><b>config/cities.yaml</b> metro areas</li>
          <li><b>config/agent.yaml</b> scoring weights, limits, sequence</li><li><b>config/org.yaml</b> the offer and message rules</li>
          <li><b>github.com/imthegoodboy/fieldscout</b></li></ul></div></body></html>""")
        time.sleep(1.0)

    return {"intro": intro, "trust": trust, "sequence": sequence, "start": start, "ticket": ticket, "activity": activity,
            "prospects": prospects, "drawer": drawer, "edit": edit, "send": send, "board": board, "export": export, "outro": outro}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", type=int, required=True)
    ap.add_argument("--base", default="http://127.0.0.1:8765")
    ap.add_argument("--out", default=str(ROOT / "exports" / "fieldscout-demo.mp4"))
    ap.add_argument("--voice", default="Microsoft Zira Desktop")
    ap.add_argument("--no-send", action="store_true")
    args = ap.parse_args()

    import imageio_ffmpeg
    from playwright.sync_api import sync_playwright

    env = dotenv_values(ROOT / ".env")
    os.environ["_DEMO_PW"] = env.get("APP_PASSWORD") or ""
    work = Path(tempfile.mkdtemp(prefix="fs_demo_"))
    print("work dir:", work)

    durations = {}
    for sid, text in SCENES:
        durations[sid] = tts(text, work / f"{sid}.wav", args.voice)
    print("narration seconds:", round(sum(durations.values()), 1))

    # The tour edits one real message to show editing; remember the originals and restore them afterwards.
    from fieldscout import db
    top = next(iter(db.companies_for_run(args.run, statuses=["ranked"])), None)
    saved = None
    if top:
        saved = {"edited_by_hand": top.get("edited_by_hand"), "checked": top.get("checked_by_human"),
                 "messages": {m["id"]: (m["subject"], m["body"]) for m in db.messages_for(top["id"]) if m["status"] != "sent"}}

    offsets: dict[str, float] = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        ctx = browser.new_context(viewport={"width": W, "height": H}, record_video_dir=str(work), record_video_size={"width": W, "height": H},
                                  accept_downloads=True, device_scale_factor=1)
        ctx.add_init_script(INIT_JS)
        page = ctx.new_page()
        t0 = time.monotonic()
        tour = Tour(page, args.base, args.run, not args.no_send)
        actions = scene_actions(tour)
        for sid, text in SCENES:
            start = time.monotonic()
            offsets[sid] = start - t0
            try:
                tour.cap(text)
            except Exception:
                pass
            try:
                actions[sid]()
                tour.cap(text)
            except Exception as e:
                print(f"scene {sid}: {e}")
            remaining = durations[sid] + 0.7 - (time.monotonic() - start)
            if remaining > 0:
                time.sleep(remaining)
        try:
            tour.cap("")
        except Exception:
            pass
        time.sleep(1.0)
        total = time.monotonic() - t0
        video_path = page.video.path()
        ctx.close(); browser.close()
    print("recorded seconds:", round(total, 1))
    sent = top and any(m["status"] == "sent" for m in db.messages_for(top["id"]))
    if top and saved and not sent:  # if the edited email was really sent, the "edited by hand" mark is the truth: keep it
        db.update("companies", top["id"], {"edited_by_hand": saved["edited_by_hand"] or "", "checked_by_human": saved["checked"] or 0})
        for mid, (subj, body) in saved["messages"].items():
            m = db.get("messages", mid)
            if m and m["status"] != "sent":
                db.update("messages", mid, {"subject": subj, "body": body})
        print("restored the demo edit")

    ff = imageio_ffmpeg.get_ffmpeg_exe()
    inputs, filters = [], []
    for i, (sid, _) in enumerate(SCENES):
        inputs += ["-i", str(work / f"{sid}.wav")]
        ms = int(offsets[sid] * 1000)
        filters.append(f"[{i}:a]adelay={ms}|{ms},aresample=44100[a{i}]")
    mix = "".join(f"[a{i}]" for i in range(len(SCENES)))
    filt = ";".join(filters) + f";{mix}amix=inputs={len(SCENES)}:normalize=0,apad[aout]"
    narration = work / "narration.wav"
    subprocess.run([ff, "-y", *inputs, "-filter_complex", filt, "-map", "[aout]", "-t", f"{total:.2f}", str(narration)],
                   check=True, capture_output=True)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([ff, "-y", "-i", str(video_path), "-i", str(narration), "-map", "0:v", "-map", "1:a",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "22", "-pix_fmt", "yuv420p", "-r", "25",
                    "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart", str(out)], check=True, capture_output=True)
    (out.with_suffix(".json")).write_text(json.dumps({"scenes": offsets, "durations": durations, "total": total}, indent=2))
    print("video:", out, f"({out.stat().st_size / 1e6:.1f} MB, {total / 60:.1f} min)")
    shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
