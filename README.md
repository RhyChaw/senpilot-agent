# Regulatory Filing Email Agent (Senpilot Challenge)

An AI email agent for the data-ingestion side of a regulatory-research tool. You email
it a **matter number** and a **document type**; it navigates the Nova Scotia UARB public
documents database, downloads up to 10 of those documents, ZIPs them, and replies with
the ZIP attached plus a natural-language summary of the matter.

> Example in → out
>
> **In:** *"Hi Agent, can you give me Other Documents files from M12205? Thanks!"*
>
> **Out:** *"M12205 is about the Halifax Regional Water Commission – Windsor Street
> Exchange Redevelopment Project – $69,275,000. It relates to Capital Expenditure
> Approvals within the Water category. The matter has an initial filing on 04/07/2025 and
> a final filing/decision date of 10/23/2025. Across the matter I found 13 Exhibits,
> 5 Key Documents, 42 Other Documents, and no Transcripts or Recordings. I downloaded 10
> out of the 42 Other Documents and am attaching them as a ZIP here."* — with the ZIP
> attached.

## How it works

```
inbox (Gmail API)
   │  unread email
   ▼
parser.py     ── Claude reads the email → {matter_number, doc_type}  (regex fallback)
   ▼
scraper.py    ── Playwright drives the UARB site:
   │              search matter → open it → read metadata + tab counts
   │              → open the requested tab → "GO GET IT" on each row → download PDFs
   ▼
main.py       ── ZIP the files (capped at Gmail's 25 MB limit)
   ▼
summarizer.py ── Claude drafts the summary email  (template fallback)
   ▼
gmail_client.py ── reply to the sender with the summary + ZIP attached
```

### The key technical challenge

`https://uarb.novascotia.ca/fmi/webd/UARB15` is a **FileMaker WebDirect / Vaadin 8**
application. There are **no native form inputs and no REST API** — the page is rendered
server-side and every interaction round-trips over websockets. So scraping with plain
HTTP requests is impossible; the agent drives the **real UI with Playwright**, selecting
elements by visible text/labels (Vaadin's element ids are dynamic) and clicking by
coordinate where a sticky header would otherwise intercept clicks.

Downloads were the trickiest part: clicking **GO GET IT** opens a "Download Files" dialog
with a `<docid>.pdf` button; clicking that streams the file from a **single-use session
connector URL** (`/fmi/webd/APP/connector/0/<n>/dl/<docid>.pdf`) as an attachment. The
agent intercepts that request with `page.route`, fetches the bytes inside the handler
once, and aborts the browser's own download so they don't race. Files are de-duplicated
on their real filename (the docket can list the same PDF under two doc numbers).

## Setup

Requires **Python 3.12** (Playwright's `greenlet` dependency has no wheel for 3.14 yet).

```bash
cd senpilot-agent
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
cp .env.example .env          # then fill in the values below
```

### 1. Anthropic API key
Put your key in `.env` as `ANTHROPIC_API_KEY`. (Optional — the agent falls back to a
deterministic regex parser and a templated summary if it's missing.)

### 2. Gmail for the agent inbox (Gmail API)
1. Create (or pick) a dedicated Gmail account for the agent.
2. In [Google Cloud Console](https://console.cloud.google.com/): create a project →
   **APIs & Services → Enable APIs → Gmail API → Enable**.
3. **OAuth consent screen**: External, add the agent Gmail as a **Test user**.
4. **Credentials → Create Credentials → OAuth client ID → Desktop app** → download the
   JSON as `credentials.json` in this folder.
5. First run opens a browser to grant access and caches `token.json` (auto-refreshes
   after that).

## Running

```bash
# Start the agent (polls the inbox; replies to requests)
python -m src.main
```

It prints the agent's email address on startup — that's the address to email requests to.

### Test without sending email (dry run)
Runs the full pipeline (parse → scrape → download → ZIP → summary), skipping only the
Gmail send:

```bash
python dryrun.py "Can you give me Other Documents from M12205?"
```

### Test individual pieces
```bash
python -m src.scraper M12205 "Other Documents"      # scrape + download, prints JSON
python -m src.scraper M12205 "Other Documents" --headed   # watch the browser
python -m src.parser "grab the exhibits for M12383"  # request parsing
```

## Document types
`Exhibits`, `Key Documents`, `Other Documents`, `Transcripts`, `Recordings`
(matched flexibly — "key docs", "other documents files", etc. all work).

## Behaviour & edge cases
- **Up to 10** documents per request; fewer if the tab has fewer.
- **Counts & metadata** for the whole matter are always reported, even for empty tabs.
- **Empty tab** (e.g. Transcripts = 0): replies with the counts, no attachment.
- **Matter not found**: replies that the matter wasn't found.
- **Unparseable email**: replies asking for a matter number + document type.
- **25 MB Gmail cap**: ZIP is built smallest-first up to the limit; if some large files
  don't fit (common for Exhibits, which can be 40 MB+ each), the reply notes how many of
  the downloaded files the ZIP contains.
- One bad email never crashes the poll loop.

## Notes
- The live database is authoritative and changes over time, so counts may differ from the
  challenge PDF (e.g. M12205 now shows 42 Other Documents and `$69,275,000`).
- `credentials.json`, `token.json`, `.env`, and `downloads/` are git-ignored.

## Layout
```
src/
  main.py          poll loop + ZIP packaging + reply
  gmail_client.py  Gmail API: OAuth, read unread, reply with attachment
  parser.py        email text -> {matter_number, doc_type}  (Claude + regex fallback)
  scraper.py       Playwright automation of the UARB WebDirect site
  summarizer.py    metadata + counts -> summary email  (Claude + template fallback)
  models.py        dataclasses (AgentRequest, MatterMetadata, ScrapeResult)
dryrun.py          end-to-end pipeline test without Gmail
```
