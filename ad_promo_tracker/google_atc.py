"""Capture creatives from the Google Ads Transparency Center (adstransparency.google.com).

Why a browser and not an API: Google offers no API for commercial ads, and its BigQuery
dataset covers only ads served in the EEA and Turkey, so Indian and Japanese ads are not in
it. The Transparency Center website does show them, and it publishes no robots.txt (the path
returns 404), so it disallows no automated access. We therefore load the public pages in a
headless browser exactly as a visitor would - no private endpoints are called directly, no
headers are forged, no blocks are worked around - and we stop at the first sign of a block
(captcha / "unusual traffic" / HTTP 429).

One capture = one target (brand x region) x one calendar month, using the site's own
"Custom date" filter (start-date/end-date, Pacific time), so "active in month" means
"shown at least once during that month" in Google's records.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlencode

from .config import Target, month_bounds

ATC_BASE = "https://adstransparency.google.com"
CARD_SELECTOR = "creative-preview"
HREF_RE = re.compile(r"/advertiser/(AR\d+)/creative/(CR\d+)")
COUNT_RE = re.compile(r"(~)?\s*([\d.,]+)\s*([KkMm])?\s+ads?\b")
BLOCK_MARKERS = ("unusual traffic", "not a robot", "recaptcha", "captcha-form")


class AccessBlocked(RuntimeError):
    """The site served a captcha / block page. We stop instead of trying to get around it."""


# ------------------------------------------------------------------ pure helpers (tested)
def build_url(target: Target, month: str | None = None) -> str:
    if target.platform != "google":
        raise ValueError(f"{target.name} is not a Google target")
    params: dict[str, str] = {"region": target.region}
    if target.advertiser_id:
        path = f"/advertiser/{target.advertiser_id}"
    elif target.domain:
        path = "/"
        params["domain"] = target.domain
    else:
        raise ValueError(f"{target.name}: need domain or advertiser_id")
    if month:
        start, end = month_bounds(month)
        params["start-date"], params["end-date"] = start, end
    return ATC_BASE + path + "?" + urlencode(params)


def parse_count(text: str) -> tuple[int | None, str | None]:
    """'~2K ads' -> (2000, '~2K ads'); '77 ads' -> (77, '77 ads'); 'No ads' / '0 ads' -> (0, ...)."""
    if text is None:
        return None, None
    m = COUNT_RE.search(text)
    if m:
        num = float(m.group(2).replace(",", ""))
        mult = {"k": 1_000, "m": 1_000_000}.get((m.group(3) or "").lower(), 1)
        return int(round(num * mult)), m.group(0).strip()
    if re.search(r"\bno ads\b", text, re.I):
        return 0, "No ads"
    return None, None


def parse_creative_href(href: str | None) -> tuple[str | None, str | None]:
    if not href:
        return None, None
    m = HREF_RE.search(href)
    return (m.group(1), m.group(2)) if m else (None, None)


def is_blocked(url: str, text: str, status: int | None = None) -> bool:
    if status == 429:
        return True
    if "/sorry/" in (url or ""):
        return True
    low = (text or "").lower()
    return any(m in low for m in BLOCK_MARKERS)


def guess_format(card: dict) -> str:
    text = card.get("text") or ""
    imgs = card.get("imgs") or []
    if card.get("has_video") or "videocam" in text:
        return "video"
    if any("simgad" in s for s in imgs):
        return "image"
    if card.get("iframes"):
        return "html"
    if imgs:
        return "image"
    if text.strip():
        return "text"
    return "unknown"


def advertiser_name_from_card(text: str) -> str | None:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    lines = [ln for ln in lines if ln.lower() not in {"videocam", "image", "close", "more_vert", "verified"}]
    return lines[-1] if lines else None


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


# ------------------------------------------------------------------ browser capture
_CARD_JS = """(el) => {
  const a = el.querySelector('a[href*="/creative/"]') || el.closest('a');
  const imgs = [...el.querySelectorAll('img')].map(i => i.currentSrc || i.src).filter(Boolean);
  return {
    href: a ? a.getAttribute('href') : null,
    imgs,
    text: el.innerText || '',
    has_video: !!el.querySelector('video') || /videocam/.test(el.innerText || ''),
    iframes: el.querySelectorAll('iframe').length,
    loaded: [...el.querySelectorAll('img')].every(i => i.complete),
  };
}"""


def _launch(pw, headless: bool = True):
    exe = os.environ.get("ADTRACKER_CHROMIUM")  # optional: point at a specific Chrome binary
    return pw.chromium.launch(headless=headless, **({"executable_path": exe} if exe else {}))


def _wait_for_results(page, timeout_s: float = 45) -> str:
    """Wait until either cards, an ad count, or 'no ads' text is on the page; return body text."""
    deadline = time.time() + timeout_s
    text = ""
    while time.time() < deadline:
        text = page.inner_text("body")
        if is_blocked(page.url, text):
            raise AccessBlocked(f"Blocked at {page.url}")
        if page.query_selector(CARD_SELECTOR) or parse_count(text)[0] is not None:
            return text
        time.sleep(1.0)
    return text


def capture(target: Target, month: str, data_dir: Path, *, max_creatives: int | None = None,
            scroll_delay: float = 2.5, headless: bool = True, log=print) -> dict:
    """Capture every creative the Transparency Center lists for target x month.

    Writes data_dir/months/<month>/<target>/creatives.jsonl and capture.json; screenshots go
    to data_dir/creatives/google/<creative_id>.png and are reused across months (a creative id
    is immutable), which also makes re-runs after an interruption fast.
    """
    from playwright.sync_api import sync_playwright  # imported lazily: tests don't need a browser

    scroll_delay = max(1.5, scroll_delay)
    out_dir = data_dir / "months" / month / target.name
    img_dir = data_dir / "creatives" / "google"
    out_dir.mkdir(parents=True, exist_ok=True)
    img_dir.mkdir(parents=True, exist_ok=True)
    url = build_url(target, month)
    started = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    records: dict[str, dict] = {}
    index_path = img_dir / "index.jsonl"
    index = load_index(index_path)

    with sync_playwright() as pw:
        browser = _launch(pw, headless)
        ctx = browser.new_context(viewport={"width": 1400, "height": 1000}, device_scale_factor=2,
                                  locale="en-US")
        page = ctx.new_page()
        pages: list[int] = []  # HTTP status of each results page the site itself requested
        page.on("response", lambda r: pages.append(r.status) if "SearchCreatives" in r.url else None)
        resp = page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        if resp is not None and is_blocked(page.url, "", resp.status):
            raise AccessBlocked(f"HTTP {resp.status} at {url}")
        text = _wait_for_results(page)
        reported, reported_raw = parse_count(text)
        log(f"  {target.name} {month}: site reports {reported_raw or 'unknown'}")

        if reported != 0:
            see_all = page.get_by_text(re.compile(r"^\s*See all ads\s*$", re.I))
            if see_all.count():
                see_all.first.click()
                time.sleep(scroll_delay)

            stalls, done, logged = 0, 0, 0
            while True:
                cards = page.query_selector_all(CARD_SELECTOR)
                for el in cards[done:]:
                    if max_creatives and len(records) >= max_creatives:
                        break
                    rec = _process_card(el, target, month, img_dir, index)
                    if rec and rec["creative_id"] not in records:
                        records[rec["creative_id"]] = rec
                done = len(cards)
                if max_creatives and len(records) >= max_creatives:
                    break
                page.mouse.wheel(0, 30_000)
                time.sleep(scroll_delay)
                if 429 in pages or is_blocked(page.url, page.inner_text("body")[:5000]):
                    raise AccessBlocked(f"Blocked while scrolling {url}")
                if len(page.query_selector_all(CARD_SELECTOR)) <= done:
                    stalls += 1
                    if stalls >= 3:
                        break
                else:
                    stalls = 0
                if len(records) >= logged + 200:
                    logged = len(records) // 200 * 200
                    log(f"    {len(records)} creatives...")
        browser.close()

    with open(out_dir / "creatives.jsonl", "w") as f:
        for rec in records.values():
            f.write(json.dumps(rec) + "\n")
    meta = {
        "target": target.to_dict(), "month": month, "url": url, "started_utc": started,
        "finished_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "reported_count": reported, "reported_raw": reported_raw, "captured": len(records),
        "truncated_by_max": bool(max_creatives and len(records) >= max_creatives),
        # The site pages results 40 at a time; a final page shorter than 40 means its list ended.
        # Its "~2K ads" header is a rough estimate and is often well above the list's real length.
        "result_pages": len(pages), "result_page_errors": [s for s in pages if s != 200],
        "list_ended": bool(len(records) % 40) or reported == 0,
    }
    (out_dir / "capture.json").write_text(json.dumps(meta, indent=2))
    log(f"  {target.name} {month}: captured {len(records)}")
    return meta


YT_ID_RE = re.compile(r"(?:i\.ytimg\.com/vi/|youtube\.com/(?:embed/|watch\?v=)|youtu\.be/)([A-Za-z0-9_-]{11})")


def youtube_ids(urls: list[str]) -> list[str]:
    out = []
    for u in urls or []:
        m = YT_ID_RE.search(u or "")
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out


def _frame_contents(el, depth: int = 2) -> tuple[list[str], str]:
    """Image URLs and visible text inside the card's (cross-origin) ad iframes."""
    imgs, texts = [], []

    def walk(frame, d):
        try:
            frame.wait_for_load_state("load", timeout=1_500)
        except Exception:
            pass
        try:
            imgs.extend(frame.eval_on_selector_all("img", "els => els.map(e => e.currentSrc || e.src)"))
            imgs.extend(frame.eval_on_selector_all("iframe", "els => els.map(e => e.src)"))
            t = frame.evaluate("() => document.body ? document.body.innerText : ''")
            if t and t.strip():
                texts.append(t.strip())
        except Exception:
            return
        if d > 0:
            for child in frame.child_frames:
                walk(child, d - 1)

    for handle in el.query_selector_all("iframe"):
        try:
            fr = handle.content_frame()
        except Exception:
            fr = None
        if fr is not None:
            walk(fr, depth)
    return [u for u in imgs if u and not u.startswith("data:")], "\n".join(texts)


INDEX_FIELDS = ("advertiser_id", "advertiser_name", "format", "image_urls", "youtube_ids", "ad_text",
                "image_path", "image_sha256", "detail_url")


def load_index(path: Path) -> dict[str, dict]:
    """creative_id -> what we learnt about it the first time (creatives are immutable)."""
    out = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                out[r["creative_id"]] = r
    return out


def _process_card(el, target: Target, month: str, img_dir: Path, index: dict | None = None) -> dict | None:
    base = {"platform": "google", "target": target.name, "brand": target.brand, "region": target.region,
            "month": month}
    if index is not None:
        href = el.evaluate("e => { const a = e.querySelector('a[href*=\"/creative/\"]'); return a ? a.getAttribute('href') : null }")
        _, cid = parse_creative_href(href)
        hit = index.get(cid) if cid else None
        if hit and hit.get("image_path") and (img_dir.parent.parent / hit["image_path"]).exists():
            return {**base, "creative_id": cid, **{k: hit.get(k) for k in INDEX_FIELDS}}
    try:
        el.evaluate("e => e.scrollIntoView({block: 'center'})")  # keep it clear of the sticky header
    except Exception:
        return None
    card = el.evaluate(_CARD_JS)
    for _ in range(6):  # give lazy images up to ~3 s to render
        if card.get("loaded") and (card.get("imgs") or card.get("iframes") or card.get("has_video")):
            break
        time.sleep(0.5)
        card = el.evaluate(_CARD_JS)
    adv_id, cr_id = parse_creative_href(card.get("href"))
    if not cr_id:
        return None
    frame_imgs, frame_text = ([], "")
    if card.get("iframes"):
        frame_imgs, frame_text = _frame_contents(el)
        time.sleep(0.5)  # let fonts / images inside the frame paint before the screenshot
    shot = img_dir / f"{cr_id}.png"
    if not shot.exists():
        time.sleep(0.3)
        try:
            el.screenshot(path=str(shot), timeout=15_000)
        except Exception:
            shot = None
    urls = list(dict.fromkeys((card.get("imgs") or []) + frame_imgs))
    rec = {
        **base, "advertiser_id": adv_id, "advertiser_name": advertiser_name_from_card(card.get("text")),
        "creative_id": cr_id, "format": guess_format(card), "image_urls": urls[:6],
        "youtube_ids": youtube_ids(urls), "ad_text": frame_text[:1500] or None,
        "image_path": str(shot.relative_to(img_dir.parent.parent)) if shot else None,
        "image_sha256": file_sha256(shot) if shot else None,
        "detail_url": ATC_BASE + card["href"] if card.get("href", "").startswith("/") else card.get("href"),
    }
    if index is not None and shot:
        entry = {"creative_id": cr_id, **{k: rec.get(k) for k in INDEX_FIELDS}}
        index[cr_id] = entry
        with open(img_dir / "index.jsonl", "a") as f:  # append now, so an interrupted run keeps it
            f.write(json.dumps(entry) + "\n")
    return rec


# ------------------------------------------------------------------ YouTube titles (official oEmbed)
OEMBED = "https://www.youtube.com/oembed"


def youtube_titles(video_ids: list[str], cache_path: Path, *, delay: float = 1.0, session=None,
                   log=print) -> dict[str, str | None]:
    """Titles of the ads' YouTube videos via YouTube's public oEmbed endpoint, cached forever."""
    import requests
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    todo = [v for v in dict.fromkeys(video_ids) if v not in cache]
    s = session or requests.Session()
    for i, vid in enumerate(todo):
        try:
            r = s.get(OEMBED, params={"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"},
                      timeout=20)
            cache[vid] = r.json().get("title") if r.status_code == 200 else None
        except Exception:
            continue  # transient: retry next run
        if i % 50 == 49:
            cache_path.write_text(json.dumps(cache, indent=0))
        time.sleep(delay)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cache, indent=0))
    if todo:
        log(f"  YouTube titles: {len(todo)} looked up")
    return {v: cache.get(v) for v in video_ids}
