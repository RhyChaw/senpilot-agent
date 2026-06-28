"""Browser automation for the Nova Scotia UARB public documents database.

The site (https://uarb.novascotia.ca/fmi/webd/UARB15) is a FileMaker WebDirect /
Vaadin app: there are no native <input> elements and no REST API, so every step is
driven through the real UI with Playwright. The flow mirrors the manual one:

    landing -> type matter # in "Go Directly to Matter" -> Search
            -> click the matter row -> matter detail (metadata + tab counts)
            -> click the requested document tab -> per row: "GO GET IT"
               -> "Download Files" dialog -> click "<docid>.pdf" (captures a
                  session connector URL) -> fetch the bytes over the shared session.

Downloads do not fire a Playwright "download" event (the file streams from a
per-click connector URL), so we capture that URL from the click and fetch it with
the browser context's request API, which shares cookies/session.
"""
from __future__ import annotations

import os
import re
import time
from typing import Optional

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

from .models import DOC_TYPES, MatterMetadata, ScrapeResult

URL = "https://uarb.novascotia.ca/fmi/webd/UARB15"

# Map the doc-type label to the prefix shown on the detail-page tab ("Exhibits - 13").
# The challenge's labels already match the site's tab labels one-to-one.
TAB_PREFIXES = {d: d for d in DOC_TYPES}


# --------------------------------------------------------------------------- #
# Low-level WebDirect helpers
# --------------------------------------------------------------------------- #
def _wait_app(page, timeout=45000):
    """Wait until the Vaadin widgets have rendered (any caption span present)."""
    page.wait_for_selector("span.fm-text-character", timeout=timeout)
    page.wait_for_timeout(2500)


def _leaf_center(page, text, exact=True):
    """Return {x, y} center of the first leaf element whose text matches, else None."""
    return page.evaluate(
        """(args) => {
          const [t, exact] = args;
          const el = [...document.querySelectorAll('*')].find(e => {
            if (e.childElementCount !== 0) return false;
            const s = (e.innerText || '').trim();
            return exact ? s === t : s.includes(t);
          });
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return {x: r.x + r.width / 2, y: r.y + r.height / 2};
        }""",
        [text, exact],
    )


def _click_leaf(page, text, exact=True, timeout=15000):
    """Coordinate-click a leaf element by its text (robust for FileMaker buttons)."""
    deadline = time.time() + timeout / 1000
    while time.time() < deadline:
        c = _leaf_center(page, text, exact)
        if c:
            page.mouse.click(c["x"], c["y"])
            return True
        page.wait_for_timeout(400)
    return False


# --------------------------------------------------------------------------- #
# Steps
# --------------------------------------------------------------------------- #
def _search_matter(page, matter_number: str):
    """Fill the 'Go Directly to Matter' box and press its Search button."""
    box = _leaf_center(page, "eg M01234", exact=False)
    if not box:
        raise RuntimeError("Could not find the 'Go Directly to Matter' input box.")
    page.mouse.click(box["x"], box["y"])
    page.wait_for_timeout(600)
    page.keyboard.type(matter_number, delay=70)
    page.wait_for_timeout(600)
    page.locator("span.fm-text-character", has_text="Search").first.click()
    page.wait_for_timeout(7000)


def _result_count(page) -> Optional[int]:
    """Read the 'Found: N' indicator on the results page, if present."""
    return page.evaluate(
        """() => {
          for (const e of document.querySelectorAll('*')) {
            if (e.childElementCount !== 0) continue;
            const m = (e.innerText || '').trim().match(/^Found(?:\\s*Count)?:\\s*(\\d+)$/i);
            if (m) return parseInt(m[1], 10);
          }
          return null;
        }"""
    )


def _open_matter(page, matter_number: str) -> bool:
    """Click the matter-number link in the results row. False if the matter is absent.

    The typed value is echoed back in the search box, so we must click the result
    row's link (a div.text in the results region, y > 150) — not the input box.
    """
    if _result_count(page) == 0:
        return False
    center = page.evaluate(
        """(m) => {
          const el = [...document.getElementsByClassName('text')].find(e =>
            (e.textContent || '').trim() === m && e.getBoundingClientRect().y > 150);
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return {x: r.x + r.width / 2, y: r.y + r.height / 2};
        }""",
        matter_number,
    )
    if not center:
        return False
    page.mouse.click(center["x"], center["y"])
    page.wait_for_timeout(8000)
    # Confirm we actually landed on a detail page (tab counts are present there).
    return bool(page.evaluate(
        """() => [...document.querySelectorAll('span.fm-text-character')]
            .some(e => /\\s-\\s\\d+$/.test((e.innerText || '').trim()))"""
    ))


def _extract_metadata(page, matter_number: str) -> MatterMetadata:
    """Read header fields (column-aligned div.text values) and tab counts."""
    data = page.evaluate(
        """() => {
          // Tab counts e.g. "Other Documents - 42"
          const counts = {};
          document.querySelectorAll('span.fm-text-character').forEach(e => {
            const m = (e.innerText || '').trim().match(/^(.+?)\\s*-\\s*(\\d+)$/);
            if (m) counts[m[1].trim()] = parseInt(m[2], 10);
          });
          // Header values render as div.text in fixed columns / rows.
          const vals = [...document.getElementsByClassName('text')].map(e => {
            const r = e.getBoundingClientRect();
            return {t: (e.textContent || '').trim(), x: Math.round(r.x), y: Math.round(r.y)};
          }).filter(o => o.t && o.y > 150 && o.y < 320 && o.t.length < 160);
          return {counts, vals};
        }"""
    )
    md = MatterMetadata(matter_number=matter_number, counts=data["counts"])
    vals = data["vals"]

    def col(lo, hi):
        return sorted((o for o in vals if lo <= o["x"] < hi), key=lambda o: o["y"])

    left = col(0, 150)        # Matter No (upper) / Status (lower)
    title = col(150, 450)     # Title - Description
    mid = col(450, 700)       # Type (upper) / Category (lower)
    d1 = col(700, 820)        # Date Received
    d2 = col(820, 940)        # Decision / Final date
    out = col(940, 1100)      # Outcome

    if len(left) >= 2:
        md.status = left[1]["t"]
    if title:
        md.title = max((o["t"] for o in title), key=len)
    else:  # fallback: longest value containing a dollar amount anywhere on the page
        dollar = [o["t"] for o in vals if "$" in o["t"]]
        if dollar:
            md.title = max(dollar, key=len)
    if mid:
        md.type = mid[0]["t"]
        if len(mid) >= 2:
            md.category = mid[1]["t"]
    if d1:
        md.date_received = d1[0]["t"]
    if d2:
        md.date_final = d2[0]["t"]
    if out:
        md.outcome = out[0]["t"]
    return md


def _open_tab(page, doc_type: str) -> bool:
    """Click the document-type tab. False if the tab can't be found."""
    prefix = TAB_PREFIXES[doc_type]
    if not _click_leaf(page, f"{prefix} - ", exact=False, timeout=12000):
        return False
    page.wait_for_timeout(6000)
    return True


def _visible_rows(page):
    """List visible 'GO GET IT' buttons with their clickable center + row doc id.

    Coordinates point at the real <button> ancestor (not the label span). We click by
    coordinate to avoid Playwright auto-scrolling a button under the sticky header.
    Only buttons clear of the header (y > 130) are returned.
    """
    return page.evaluate(
        """() => {
          const docnums = [...document.getElementsByClassName('text')]
            .filter(e => /^\\d{4,7}$/.test((e.textContent || '').trim()))
            .map(e => {const r = e.getBoundingClientRect();
                       return {id: e.textContent.trim(), y: r.y + r.height / 2};});
          const out = [];
          document.querySelectorAll('span.fm-text-character').forEach(span => {
            if ((span.innerText || '').trim() !== 'GO GET IT') return;
            let btn = span;
            while (btn && btn.tagName !== 'BUTTON') btn = btn.parentElement;
            const el = btn || span;
            const r = el.getBoundingClientRect();
            const cy = r.y + r.height / 2;
            if (cy < 130) return;  // hidden behind the sticky header
            let best = null, bd = 1e9;
            for (const d of docnums) {
              const dd = Math.abs(d.y - cy);
              if (dd < bd) {bd = dd; best = d;}
            }
            out.push({x: r.x + r.width / 2, y: cy, docid: best ? best.id : null});
          });
          return out;
        }"""
    )


def _download_one(page, ctx, bx: float, by: float, out_dir: str):
    """Click a GO GET IT button at (bx, by), grab the connector URL, fetch bytes.

    Returns (filename, path) of the actually-downloaded file, or (None, None).
    The filename returned by the dialog is the source of truth for de-duplication.
    """
    page.mouse.click(bx, by)
    try:
        page.wait_for_selector("text=Download Files", timeout=12000)
    except PWTimeout:
        return None, None
    page.wait_for_timeout(700)

    overlay = page.locator(".v-overlay-container").get_by_role("button")
    pdf_btn = None
    fname = None
    for i in range(overlay.count()):
        t = (overlay.nth(i).inner_text() or "").strip()
        if t.lower().endswith(".pdf"):
            pdf_btn, fname = overlay.nth(i), t
            break

    saved = None
    if pdf_btn:
        # The connector URL streams as an attachment (single-use). Intercept the
        # request, fetch the bytes inside the route handler exactly once, then abort
        # so the browser's download manager never competes for the same URL.
        captured: dict = {}

        def handler(route):
            try:
                resp = route.fetch()
                captured["body"] = resp.body()
            except Exception as exc:  # noqa: BLE001
                captured["error"] = exc
            finally:
                try:
                    route.abort()
                except Exception:  # noqa: BLE001
                    pass

        page.route("**/connector/**", handler)
        try:
            pdf_btn.click()
            deadline = time.time() + 25
            while "body" not in captured and "error" not in captured and time.time() < deadline:
                page.wait_for_timeout(200)
        finally:
            page.unroute("**/connector/**", handler)

        body = captured.get("body")
        if body and len(body) > 0:
            path = os.path.join(out_dir, fname)
            with open(path, "wb") as fh:
                fh.write(body)
            saved = path

    # Dismiss the dialog
    for i in range(overlay.count()):
        if (overlay.nth(i).inner_text() or "").strip().lower() == "close":
            overlay.nth(i).click()
            break
    page.wait_for_timeout(1000)
    return fname, saved


def _download_docs(page, ctx, doc_type: str, limit: int, out_dir: str) -> list[str]:
    """Download up to `limit` distinct docs from the open tab (dedupe + scroll).

    Virtualized rows recycle as we scroll, so the pre-click doc-id mapping is only a
    hint; the filename returned by the download dialog is authoritative for dedupe.
    """
    os.makedirs(out_dir, exist_ok=True)
    saved: list[str] = []
    seen: set[str] = set()
    stagnant = 0

    while len(saved) < limit and stagnant < 6:
        rows = _visible_rows(page)
        progressed = False
        for row in rows:
            if len(saved) >= limit:
                break
            # Skip rows we can already identify as downloaded (optimization only).
            if row["docid"] and row["docid"] in seen:
                continue
            fname, path = _download_one(page, ctx, row["x"], row["y"], out_dir)
            if not fname:
                continue
            if fname in seen:
                continue  # authoritative dedupe on the real filename
            seen.add(fname)
            if path:
                saved.append(path)
                progressed = True
        if len(saved) >= limit:
            break
        # Scroll the document list to load more virtualized rows.
        _scroll_list(page)
        page.wait_for_timeout(2500)
        stagnant = 0 if progressed else stagnant + 1
    return saved


def _scroll_list(page):
    """Scroll the document list area to render more rows (WebDirect virtualizes)."""
    # Hover near the list and wheel down; fall back to scrolling the scrollable div.
    try:
        page.mouse.move(640, 450)
        page.mouse.wheel(0, 1200)
    except Exception:
        page.evaluate(
            """() => {
              const els = [...document.querySelectorAll('.v-scrollable')];
              const big = els.sort((a, b) => b.clientHeight - a.clientHeight)[0];
              if (big) big.scrollTop += 1200;
            }"""
        )


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
def fetch_matter(
    matter_number: str,
    doc_type: str,
    out_dir: str,
    limit: int = 10,
    headed: bool = False,
) -> ScrapeResult:
    """Search a matter, scrape metadata + counts, and download up to `limit` docs."""
    matter_number = matter_number.strip().upper()
    if doc_type not in DOC_TYPES:
        raise ValueError(f"Unknown document type: {doc_type!r}")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not headed)
        ctx = browser.new_context(accept_downloads=True)
        page = ctx.new_page()
        try:
            page.goto(URL, wait_until="domcontentloaded")
            _wait_app(page)
            _search_matter(page, matter_number)

            if not _open_matter(page, matter_number):
                return ScrapeResult(
                    metadata=MatterMetadata(matter_number=matter_number),
                    requested_type=doc_type,
                    error=f"Matter {matter_number} was not found in the database.",
                )

            metadata = _extract_metadata(page, matter_number)
            available = metadata.counts.get(doc_type, 0)

            files: list[str] = []
            if available > 0:
                if not _open_tab(page, doc_type):
                    return ScrapeResult(
                        metadata=metadata,
                        requested_type=doc_type,
                        available_in_tab=available,
                        error=f"Could not open the '{doc_type}' tab.",
                    )
                files = _download_docs(page, ctx, doc_type, min(limit, available), out_dir)

            return ScrapeResult(
                metadata=metadata,
                requested_type=doc_type,
                downloaded_files=files,
                available_in_tab=available,
            )
        finally:
            ctx.close()
            browser.close()


if __name__ == "__main__":
    import sys
    import json

    matter = sys.argv[1] if len(sys.argv) > 1 else "M12205"
    dtype = sys.argv[2] if len(sys.argv) > 2 else "Other Documents"
    headed = "--headed" in sys.argv
    out = os.path.join("downloads", f"{matter}_{dtype.replace(' ', '_')}")
    res = fetch_matter(matter, dtype, out, headed=headed)
    print(json.dumps({
        "matter": res.metadata.matter_number,
        "title": res.metadata.title,
        "type": res.metadata.type,
        "category": res.metadata.category,
        "status": res.metadata.status,
        "date_received": res.metadata.date_received,
        "date_final": res.metadata.date_final,
        "outcome": res.metadata.outcome,
        "counts": res.metadata.counts,
        "total_files": res.metadata.total_files,
        "requested_type": res.requested_type,
        "available_in_tab": res.available_in_tab,
        "downloaded": res.downloaded_count,
        "files": res.downloaded_files,
        "error": res.error,
    }, indent=2))
