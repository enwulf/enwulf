#!/usr/bin/env python3
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

OUT = Path(os.environ.get("OUT_DIR") or Path(__file__).resolve().parent.parent / "out")
HISTORY = OUT / "history.json"
BACKFILL_MARK = OUT / "backfilled"
API = "https://wakatime.com/api/v1"
UA = "readme-coding-time"
ACTIVE = 60

THEMES = {
    "dark": dict(bg="#0d1117", border="#30363d", text="#e6edf3", muted="#8b949e",
                 bar="#1f6feb", bar_today="#58a6ff", empty="#21262d",
                 up="#3fb950", down="#f85149"),
    "light": dict(bg="#ffffff", border="#d0d7de", text="#1f2328", muted="#656d76",
                  bar="#54aeff", bar_today="#0969da", empty="#eaeef2",
                  up="#1a7f37", down="#cf222e"),
}


class WakaTime:
    def __init__(self, token):
        self.auth = f"Bearer {token}"

    def call(self, path, body=None, optional=False):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"{API}{path}", data=data, headers={
            "Authorization": self.auth, "User-Agent": UA,
            "Content-Type": "application/json"})
        for attempt in range(8):
            try:
                with urllib.request.urlopen(req, timeout=90) as r:
                    res = json.load(r)
                    stale = r.status == 202 or (
                        isinstance(res.get("data"), dict)
                        and res["data"].get("is_up_to_date") is False)
                    if not stale or attempt == 7:
                        return res
            except urllib.error.HTTPError as e:
                if optional and e.code in (400, 402, 403, 404):
                    return None
                if e.code not in (429, 500, 502, 503, 504) or attempt == 7:
                    raise
            time.sleep(15)
        return None


def download_daily_dump(waka):
    def latest():
        dumps = waka.call("/users/current/data_dumps")["data"]
        dumps = [d for d in dumps if d.get("type") == "daily" and not d.get("has_failed")]
        return max(dumps, key=lambda d: d["created_at"], default=None)

    dump = latest()
    if not dump or dump["created_at"][:10] < str(date.today() - timedelta(days=1)):
        print("Requesting a new daily data dump...")
        waka.call("/users/current/data_dumps",
                  body={"type": "daily", "email_when_finished": False})
    for _ in range(60):
        dump = latest()
        if dump and dump.get("download_url") and not dump.get("is_processing"):
            break
        if dump:
            print(f"  {dump.get('status')} {dump.get('percent_complete') or 0:.0f}%")
        time.sleep(15)
    else:
        print("Data dump is not ready yet, will try again next run")
        return {}

    req = urllib.request.Request(dump["download_url"], headers={"User-Agent": UA})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                payload = json.load(r)
            break
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == 4:
                print(f"Could not download the data dump ({e}), will try again next run")
                return {}
            time.sleep(10)
    return parse_dump(payload)


def parse_dump(payload):
    days = {}
    for d in payload.get("days", []):
        day = d.get("date") or (d.get("range") or {}).get("date")
        if day:
            days[day[:10]] = round((d.get("grand_total") or {}).get("total_seconds") or 0)
    print(f"Imported {len(days)} days from the data dump")
    return days


def fetch(token, backfill, dump_file=None):
    waka = WakaTime(token)
    user = waka.call("/users/current")["data"]
    tz_name = user.get("timezone") or "UTC"
    try:
        today = datetime.now(ZoneInfo(tz_name)).date()
    except ZoneInfoNotFoundError:
        today = date.today()

    days = {}
    if backfill or not BACKFILL_MARK.exists():
        if dump_file:
            days = parse_dump(json.loads(Path(dump_file).read_text(encoding="utf-8")))
        else:
            days = download_daily_dump(waka)
        if days:
            OUT.mkdir(parents=True, exist_ok=True)
            BACKFILL_MARK.write_text(str(date.today()) + "\n")

    start = today - timedelta(days=13)
    res = waka.call(f"/users/current/summaries?start={start}&end={today}&timezone={tz_name}")
    for d in res["data"]:
        days[d["range"]["date"]] = round(d["grand_total"]["total_seconds"] or 0)

    at = waka.call("/users/current/all_time_since_today")["data"]
    total, since = at["total_seconds"], (at.get("range") or {}).get("start")
    stats = (waka.call("/users/current/stats/all_time", optional=True) or {}).get("data") or {}
    best = stats.get("best_day") or {}

    return dict(today=today, days=days, total=round(total), since=since,
                best=(best["date"], round(best["total_seconds"])) if best.get("date") else None)


def mock():
    today = date.today()
    rnd = random.Random(7)
    days = {str(today - timedelta(days=i)):
            0 if rnd.random() < 0.12 else rnd.randint(1800, 9 * 3600)
            for i in range(400)}
    return dict(today=today, days=days, best=("2025-03-14", 11 * 3600 + 4 * 60),
                total=1284 * 3600 + 37 * 60, since="2024-01-02")


def load_history():
    return json.loads(HISTORY.read_text()) if HISTORY.exists() else {}


def save_history(history):
    OUT.mkdir(parents=True, exist_ok=True)
    HISTORY.write_text(json.dumps(dict(sorted(history.items())), indent=1) + "\n")


def metrics(src, history):
    today = src["today"]
    active = lambda d: history.get(str(d), 0) >= ACTIVE

    window = [today - timedelta(days=13 - i) for i in range(14)]
    secs = [history.get(str(d), 0) for d in window]
    total14 = sum(secs)

    first = min(history) if history else str(today)
    delta = None
    if first <= str(today - timedelta(days=27)):
        prev = sum(history.get(str(today - timedelta(days=i)), 0) for i in range(14, 28))
        if prev:
            delta = (total14 - prev) / prev * 100

    day = today if active(today) else today - timedelta(days=1)
    streak = 0
    while active(day):
        streak += 1
        day -= timedelta(days=1)

    longest = run = 0
    prev_day = None
    for d in sorted(k for k, v in history.items() if v >= ACTIVE):
        cur = date.fromisoformat(d)
        run = run + 1 if prev_day and cur - prev_day == timedelta(days=1) else 1
        longest, prev_day = max(longest, run), cur

    best = max(history.items(), key=lambda kv: kv[1], default=None)
    if src["best"] and (not best or src["best"][1] >= best[1]):
        best = src["best"]

    return dict(window=window, secs=secs, total14=total14, delta=delta,
                avg=total14 / 14, streak=streak, longest=max(longest, streak),
                best=best, total=src["total"], since=src["since"], today=today)


def hm(seconds):
    h, m = divmod(int(seconds) // 60, 60)
    return f"{h:,}h {m}m" if h else f"{m}m"


def days_word(n):
    return f"{n} day" if n == 1 else f"{n} days"


def render(m, c):
    W, H, P = 720, 352, 32
    font = ("-apple-system, BlinkMacSystemFont, 'Segoe UI', 'Noto Sans', "
            "Helvetica, Arial, sans-serif")
    out = []
    add = out.append

    add(f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
        f'viewBox="0 0 {W} {H}" role="img" aria-label="Coding time">')
    add(f"""<style>
  text {{ font-family: {font}; font-variant-numeric: tabular-nums; }}
  .label {{ font-size: 11px; font-weight: 600; letter-spacing: 1.4px; fill: {c['muted']}; }}
  .big {{ font-size: 34px; font-weight: 700; fill: {c['text']}; }}
  .mid {{ font-size: 20px; font-weight: 600; fill: {c['text']}; }}
  .sub {{ font-size: 12px; font-weight: 400; fill: {c['muted']}; }}
  .day {{ font-size: 11px; fill: {c['muted']}; }}
  .bar {{ transform-box: fill-box; transform-origin: bottom;
          animation: grow .7s cubic-bezier(.2,.8,.2,1) both; }}
  .fade {{ animation: fade .6s ease-out both; }}
  @keyframes grow {{ from {{ transform: scaleY(0); }} to {{ transform: scaleY(1); }} }}
  @keyframes fade {{ from {{ opacity: 0; }} to {{ opacity: 1; }} }}
</style>""")
    add(f'<rect x=".5" y=".5" width="{W-1}" height="{H-1}" rx="10" '
        f'fill="{c["bg"]}" stroke="{c["border"]}"/>')

    col2 = 380
    add(f'<text x="{P}" y="44" class="label">ALL TIME</text>')
    add(f'<text x="{P}" y="86" class="big">{hm(m["total"])}</text>')
    if m["since"]:
        since = datetime.strptime(m["since"][:10], "%Y-%m-%d").strftime("%b %Y")
        add(f'<text x="{P}" y="108" class="sub">since {since}</text>')

    add(f'<text x="{col2}" y="44" class="label">LAST 14 DAYS</text>')
    add(f'<text x="{col2}" y="86" class="big">{hm(m["total14"])}</text>')
    if m["delta"] is not None:
        d = m["delta"]
        color, arrow = (c["up"], "↑") if d >= 0 else (c["down"], "↓")
        add(f'<text x="{col2}" y="108" class="sub"><tspan fill="{color}" '
            f'font-weight="600">{arrow} {abs(d):.0f}%</tspan> vs previous 14 days</text>')

    add(f'<line x1="{P}" y1="130" x2="{W-P}" y2="130" stroke="{c["border"]}"/>')

    top, bottom = 164, 236
    gap = 10
    bw = (W - 2 * P - 13 * gap) / 14
    peak = max(m["secs"]) or 1
    peak_i = m["secs"].index(peak) if max(m["secs"]) else None
    for i, (day, s) in enumerate(zip(m["window"], m["secs"])):
        x = P + i * (bw + gap)
        is_today = day == m["today"]
        if s:
            h = max(4, (bottom - top) * s / peak)
            fill = c["bar_today"] if is_today else c["bar"]
        else:
            h, fill = 3, c["empty"]
        add(f'<rect class="bar" style="animation-delay:{i*35}ms" x="{x:.1f}" '
            f'y="{bottom-h:.1f}" width="{bw:.1f}" height="{h:.1f}" rx="3" fill="{fill}"/>')
        if i == peak_i:
            add(f'<text class="day fade" style="animation-delay:600ms" x="{x+bw/2:.1f}" '
                f'y="{bottom-h-7:.1f}" text-anchor="middle">{hm(s)}</text>')
        label = "Today" if is_today else day.strftime("%a")
        extra = f' font-weight="600" fill="{c["text"]}"' if is_today else ""
        add(f'<text x="{x+bw/2:.1f}" y="{bottom+18}" class="day" '
            f'text-anchor="middle"{extra}>{label}</text>')

    add(f'<line x1="{P}" y1="272" x2="{W-P}" y2="272" stroke="{c["border"]}"/>')

    stats = [("DAILY AVERAGE", hm(m["avg"]), "last 14 days"),
             ("CURRENT STREAK", days_word(m["streak"]),
              f"best {m['longest']}" if m["longest"] > m["streak"] else "record")]
    if m["best"]:
        b = date.fromisoformat(m["best"][0][:10])
        stats.append(("BEST DAY", hm(m["best"][1]), f"{b:%b} {b.day}, {b.year}"))
    colw = (W - 2 * P) / 3
    for i, (label, value, extra) in enumerate(stats):
        x = P + i * colw
        add(f'<text x="{x:.0f}" y="298" class="label">{label}</text>')
        tail = f'<tspan class="sub" dx="8">{extra}</tspan>' if extra else ""
        add(f'<text x="{x:.0f}" y="322" class="mid">{value}{tail}</text>')

    add("</svg>")
    return "\n".join(out)


def main():
    if "--mock" in sys.argv:
        src = mock()
        history = src["days"]
    else:
        token = os.environ.get("WAKATIME_TOKEN")
        if not token:
            sys.exit("WAKATIME_TOKEN is not set")
        history = load_history()
        dump_file = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--dump-file=")), None)
        src = fetch(token, backfill="--backfill" in sys.argv or bool(dump_file), dump_file=dump_file)
        history.update(src["days"])
        save_history(history)

    m = metrics(src, history)
    OUT.mkdir(parents=True, exist_ok=True)
    for name, colors in THEMES.items():
        (OUT / f"coding-time-{name}.svg").write_text(
            render(m, colors), encoding="utf-8", newline="\n")
    print(f"total={hm(m['total'])} last14={hm(m['total14'])} "
          f"streak={m['streak']} longest={m['longest']} days={len(history)}")


if __name__ == "__main__":
    main()
