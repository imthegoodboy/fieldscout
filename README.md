<p align="center">
  <img src="docs/screenshots/landing.png" alt="FieldScout landing page" width="100%">
</p>

# FieldScout

**Give it an industry and a city. Get back the businesses that will say yes.**

FieldScout is an open-source AI business-development agent. It finds real workshops, labs and factories, traces the
one person who can approve a visit, ranks them, writes the first email and LinkedIn note for each, sends them, and
follows up until someone answers. Built for Human Archive's partnerships brief: line up businesses with skilled,
hands-on work that will host a 1–2 day paid filming visit.

<p>
  <a href="https://fieldscout-woad.vercel.app"><b>Live showcase</b></a> &nbsp;|&nbsp;
  <a href="#demo-video"><b>Demo video</b></a> &nbsp;|&nbsp;
  <a href="#quick-start"><b>Quick start</b></a> &nbsp;|&nbsp;
  <a href="docs/WRITEUP.md"><b>Write-up</b></a>
</p>

### For judges: try it in the browser

| | |
|---|---|
| **Live showcase** | https://fieldscout-woad.vercel.app |
| **Password** | `fieldscout-demo` |
| **Access** | Read-only: browse the ranked list, open any business to see its checks, sources, contacts and drafted messages, and download the XLSX/CSV. Nothing can be changed or sent from the showcase. |

The full agent (research runs, sending, follow-ups) runs locally; see [Quick start](#quick-start).

```bash
fieldscout run "Repair and Servicing" "Delhi NCR"   # find, verify, rank, write messages, export the sheet
fieldscout outreach 3 --top 10                      # first email + LinkedIn note to the top 10
fieldscout followup                                 # daily: check replies, send what's due
fieldscout web                                      # the same, in a browser app
```

## What it looks like

| Run in progress | Ranked prospects |
|---|---|
| ![Run ticket with seven stages](docs/screenshots/run.png) | ![Ranked prospect table](docs/screenshots/prospects.png) |
| **Why the agent trusts a business** | **Outreach board** |
| ![Business detail with checks, sources and messages](docs/screenshots/drawer.png) | ![Outreach sequence status](docs/screenshots/outreach.png) |

<sub>Personal names, emails and phone numbers are blurred in these screenshots.</sub>

## How it works

```mermaid
flowchart LR
    A[Industry + city] --> B[1 Profile<br/>sub-types, search phrases,<br/>map tags, titles]
    B --> C[2 Discover<br/>web search, list articles,<br/>OpenStreetMap]
    C --> D[3 Research<br/>website pages, LinkedIn<br/>people + company size]
    D --> E[4 Qualify<br/>LLM fit scores +<br/>code verification]
    E --> F[5 Rank<br/>weighted score,<br/>why-this-one line]
    F --> G[6 Write<br/>email, LinkedIn note,<br/>follow-ups]
    G --> H[7 Export<br/>Google Sheet, XLSX, CSV]
    H --> I[Outreach<br/>Gmail via Composio,<br/>LinkedIn via browser]
    I -->|reply / opt-out / bounce| J[Stop]
```

| Stage | What happens | Tools |
|---|---|---|
| Profile | Loads the industry's targeting profile. Unknown industry: the LLM drafts one and saves it to `config/industries/` for review. | YAML, Mistral |
| Discover | ~60 searches spread over sub-types × areas × phrasing; opens "top 10" articles; pulls mapped places from OpenStreetMap. The LLM only labels results and copies names out of them. | DuckDuckGo/Bing/Brave via `ddgs` (free), OpenStreetMap Nominatim + Overpass (free), optional Serper or Mistral web search |
| Research | Finds the official site, reads home/about/team/contact/branch pages, extracts branches, team size, services and named people with exact quotes. Searches LinkedIn for decision-makers and the company page for employee counts. | httpx, BeautifulSoup, Mistral Small |
| Qualify | Scores hands-on skill, scale and decision speed from the evidence only; estimates workers; lists 2–3 recordable tasks. Code scores contactability and evidence. Unprovable businesses are rejected. | Mistral Medium + rules |
| Rank | Weighted score (weights in `config/agent.yaml`), priority High/Medium/Low, and a comparative "why this company". | |
| Write | Opening email, LinkedIn note (≤300 chars), follow-up email, LinkedIn follow-up, closing email, checked for length and placeholders. | Mistral Medium, `config/org.yaml` |
| Export | Every column the brief asks for, plus score, contact details and the agent's verification notes. | Composio Google Sheets or a service account, openpyxl |
| Outreach | Gmail through Composio (or SMTP). LinkedIn through your own logged-in browser (Playwright). Stops on reply, opt-out or bounce. | Composio, Playwright |

### Nothing is invented

The brief says one invented name hurts more than ten missing ones. So the model is never asked to *know* anything:

- **Names must be on the page.** A business or person is kept only if the name literally appears in the search result, article, map entry or website it came from.
- **Quotes are checked again.** Branch counts and team sizes need a quote that is found word for word in the page, containing the same number.
- **People are tied to the business.** A LinkedIn profile counts only if its own search result mentions the business (the model must quote it; code re-checks the quote) and the profile address matches the name. Website people must have a staff title, so testimonials don't sneak in.
- **No proof, no row.** Without a live website showing its name, a map listing or a company page, a business goes to the *Rejected* list with the reason.
- **Empty beats guessed.** If no person can be traced, the contact cells stay empty. Emails are only ones published by the business.

## Quick start

Python 3.10+.

```bash
git clone https://github.com/imthegoodboy/fieldscout && cd fieldscout
python -m venv .venv && .venv/Scripts/activate      # macOS/Linux: source .venv/bin/activate
pip install -e .
cp .env.example .env                                 # add MISTRAL_API_KEY (the only key needed to research)
fieldscout doctor                                    # checks keys and connections
fieldscout run "Repair and Servicing" "Delhi NCR"
fieldscout web                                       # http://127.0.0.1:8765
```

To send:

```bash
# Email (Composio Gmail): add COMPOSIO_API_KEY to .env, then
fieldscout connect-gmail            # approve Gmail in the browser
fieldscout connect-sheets           # optional: Google Sheets export, no Google Cloud setup
# LinkedIn: log in once in the automation browser (session is saved locally)
playwright install chromium && fieldscout linkedin-login
fieldscout test-send --email --linkedin
```

**Test mode is on by default** (`TEST_MODE=true`): every email goes to `TEST_EMAIL` and every LinkedIn message to
`TEST_LINKEDIN_URL`. The intended recipient is recorded and shown, but no business is contacted.

## Commands

| Command | What it does |
|---|---|
| `fieldscout run INDUSTRY CITY [-n 50]` | Full pipeline to a ranked, exported list |
| `fieldscout resume RUN` | Continue a stopped or failed run where it left off |
| `fieldscout show RUN` / `runs` | Ranked list / list of runs |
| `fieldscout outreach RUN --top N [--channels email,linkedin]` | Start the sequence and send step 1 |
| `fieldscout followup` | Check replies, send due follow-ups (schedule daily) |
| `fieldscout mark ID replied\|opted_out\|paused\|checked` | Record a reply that came by phone/WhatsApp, or a manual check |
| `fieldscout export RUN [--sheets]` | CSV + XLSX (+ Google Sheet) |
| `fieldscout profile INDUSTRY` / `industries` | Show or draft a targeting profile / list them |
| `fieldscout connect-gmail` / `connect-sheets` / `linkedin-login` | One-time connections |
| `fieldscout doctor` / `test-send` | Health check / send one test message |
| `fieldscout web` | Browser app |
| `fieldscout publish-run RUN --to URL` | Copy a finished run into a hosted instance |

## Configuration: nothing industry-specific is in the code

| File | What lives there |
|---|---|
| `config/industries/*.yaml` | Sub-types with how valuable their footage is, search phrases, OpenStreetMap tags, recordable tasks, decision-maker titles, exclusions, worker-estimate heuristic. Seven ship: repair, healthcare, labs, deep tech, manufacturing, construction, energy. |
| `config/cities.yaml` | Metro regions split into areas (Delhi NCR → Delhi, Gurugram, Noida, Ghaziabad, Faridabad). Any other city works without an entry. |
| `config/org.yaml` | Who is asking, the offer, what makes a good fit, rules every message must follow. |
| `config/agent.yaml` | Models, search budget, scoring weights, priority thresholds, sequence, daily limits, send window. |
| `config/linkedin.yaml` | LinkedIn button labels and selectors (fix here when LinkedIn changes its UI). |
| `.env` | Keys, sender details, test-mode recipients, app passwords. Never committed. |

## Outreach and account safety

| Day | Channel | Message |
|---|---|---|
| 0 | Email | Opening email |
| 0 | LinkedIn | Connection request with a note |
| 3 | Email | Follow-up in the same thread |
| 6 | LinkedIn | Follow-up DM, only once they've accepted |
| 10 | Email | Polite close-the-loop |

Stops on any reply, "not interested"/"stop", or a bounce. Plain-text emails with no links or attachments, an opt-out
line, 40 emails and 15 LinkedIn actions a day by default, 40–90 s random gaps, sending only 9:00–19:00 IST Mon–Sat,
human-like typing in the browser, and no blank invites when LinkedIn's note quota runs out.

## Deploy

- **Vercel (read-only showcase)**: `python scripts/deploy_vercel.py --runs 3`. Bundles finished runs, password-protects
  them (`VIEW_PASSWORD`), uploads no API keys. Live: https://fieldscout-woad.vercel.app
- **Docker / Render / Railway / Fly (full agent)**: `docker build -t fieldscout . && docker run -p 7860:7860 --env-file .env fieldscout`,
  or one click with `render.yaml`. Set `APP_PASSWORD` (full access) and `VIEW_PASSWORD` (read-only) before exposing it.
- LinkedIn sending stays on your own computer: LinkedIn blocks logins from cloud servers.

## Demo video

A 4-minute narrated walkthrough of the real app (what it is, how the list is verified, the Delhi NCR run, a live
test-mode email send, follow-ups and export) is linked from the submission. It is generated rather than recorded by
hand: `python scripts/make_demo_video.py --run 3` drives the app with Playwright, narrates each scene with the Windows
voice, adds subtitles and stitches the MP4 with ffmpeg, so it can be re-made after any change.

## Cost and speed

A 50-business run makes a few hundred Mistral calls (mostly Mistral Small) and a few hundred free searches: well under
**$1** and roughly **30–45 minutes**, dominated by free search-engine rate limits. Everything is cached and resumable.
For 500 businesses, raise `discovery.max_search_queries` and `enrich.max_companies`, add a paid search key (Serper)
to remove the rate limits, and run cities in parallel.

## Project layout

```
fieldscout/
  pipeline.py        orchestration, resume, sheet rows
  discover.py        search + articles + OpenStreetMap -> candidate pool
  research.py        websites, LinkedIn people + company size, contact choice
  qualify.py         fit scoring, evidence/contactability, ranking
  compose.py         message sequence writer with checks
  verify.py          every non-LLM verification rule
  outreach/          email.py (Composio/SMTP), linkedin.py (Playwright), sequencer.py
  sheets_composio.py Google Sheets via Composio
  web/               FastAPI app, landing page, login, static UI
config/              everything you'd change per industry, city or organisation
scripts/             Vercel / Hugging Face deploy, demo video
tests/               pytest (verification rules, export, LinkedIn helpers, web auth)
```

`pytest -q` runs the test suite.

## Licence

MIT.
