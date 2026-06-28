"""End-to-end dry run WITHOUT Gmail: parse an email -> scrape -> zip -> summary.

Usage:
    python dryrun.py "Can you give me Other Documents from M12205?"

Exercises the whole agent pipeline except the actual email send, so you can verify
parsing, scraping/downloads, ZIP packaging (with the 25 MB cap), and the summary text.
"""
import os
import sys
import zipfile

from dotenv import load_dotenv

from src.main import _build_zip
from src.parser import parse_request
from src.scraper import fetch_matter
from src.summarizer import make_summary

load_dotenv()


def main():
    text = " ".join(sys.argv[1:]) or "Can you give me Other Documents from M12205?"
    print(f"INBOUND: {text!r}\n")

    req = parse_request("", text)
    if not req:
        print("Could not parse a request -> agent would ask for clarification.")
        return
    print(f"PARSED:  matter={req.matter_number}  doc_type={req.doc_type}\n")

    out_dir = os.path.join("downloads", f"{req.matter_number}_{req.doc_type.replace(' ', '_')}")
    os.makedirs(out_dir, exist_ok=True)
    print("Scraping + downloading (headless browser)…")
    res = fetch_matter(req.matter_number, req.doc_type, out_dir, limit=10,
                       headed=os.environ.get("HEADED", "0") == "1")

    zip_path, attached = (None, 0)
    if res.downloaded_files:
        zip_path, attached = _build_zip(res.downloaded_files, os.path.join(out_dir, "bundle.zip"))

    print("\n" + "=" * 70)
    print("REPLY EMAIL BODY:\n")
    print(make_summary(res))
    print("=" * 70)
    print(f"\nMetadata: type={res.metadata.type!r} category={res.metadata.category!r} "
          f"status={res.metadata.status!r}")
    print(f"Dates: received={res.metadata.date_received} final={res.metadata.date_final}")
    print(f"Counts: {res.metadata.counts}  total={res.metadata.total_files}")
    print(f"Downloaded {res.downloaded_count}/{res.available_in_tab} {res.requested_type}")
    if zip_path:
        size_mb = os.path.getsize(zip_path) / 1e6
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            valid = all(zf.read(n)[:5] == b"%PDF-" for n in names)
        print(f"ZIP: {zip_path} ({size_mb:.1f} MB), {attached} files attached, "
              f"all valid PDFs: {valid}")
    if res.error:
        print(f"ERROR: {res.error}")


if __name__ == "__main__":
    main()
