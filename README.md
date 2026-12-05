# FieldScout

**An AI business-development agent.** Give it an industry and a city. It comes back with a ranked list of
real, checkable businesses and the right person to contact at each, writes the first email and LinkedIn
note, sends them, and follows up until someone replies.

Built for Human Archive's partnerships brief: find workplaces with skilled, hands-on work (repair
workshops, labs, factories, clinics…) that will host a 1–2 day paid filming visit, and line them up fast.

```
fieldscout run "Repair and Servicing" "Delhi NCR"        # find, verify, rank, write messages, export
fieldscout outreach 1 --top 10                            # send first email + LinkedIn note to the top 10
fieldscout followup                                       # daily: check replies, send due follow-ups
fieldscout web                                            # the same thing in a browser app
```

## What it does

| Step | What happens | Data source / tool |
|---|---|---|
| 1. Profile | Loads the industry's targeting profile (sub-types, search phrases, map tags, decision-maker titles). Unknown industry → the LLM drafts one and saves it to `config/industries/` for you to review. | YAML, Mistral |
| 2. Discover | ~60 web searches spread over sub-types × areas × query templates; reads "top 10" list articles; pulls mapped places from OpenStreetMap. The LLM only *labels* results and copies names out of them — every name is then string-matched against the text it came from. Duplicates merge by name/domain; repeated map names reveal chains. | DuckDuckGo/Bing/Brave via `ddgs` (free), OpenStreetMap Nominatim + Overpass (free), optional Serper / Mistral web search |
| 3. Research | For the top ~110 candidates: finds the official site, reads home/about/team/contact/branches pages, extracts branches, team size, services and named people **with exact quotes** (quotes are re-checked against the page). Searches LinkedIn (`site:linkedin.com/in "<company>" founder OR owner…`) for decision-makers and the company page for employee counts. | httpx + BeautifulSoup, Mistral Small, web search |
| 4. Qualify & verify | The LLM scores hands-on skill, scale and decision speed from the evidence only, estimates workers and lists 2–3 recordable tasks. Deterministic checks score contactability and evidence. **A business with no independent proof (live site showing its name, map listing, LinkedIn page) is dropped.** | Mistral Medium + code checks |
| 5. Rank | Final score = weighted sum (weights in `config/agent.yaml`). Top N ranked; the LLM writes the comparative "why this company" line. | |
| 6. Write | Opening email, LinkedIn connection note (≤300 chars), follow-up email, LinkedIn follow-up, closing email — personalised with the business's own tasks, checked for length/placeholders. | Mistral Medium, `config/org.yaml` |
| 7. Export | Google Sheet (service account) + XLSX + CSV with every column the brief asks for, plus score, contact details and the agent's verification notes. | gspread, openpyxl |
| 8. Outreach | Email through Gmail via **Composio** (or plain SMTP). LinkedIn through a real logged-in browser (Playwright) — connection note if not connected, DM if connected. Follow-ups by schedule; stops on reply, opt-out or bounce. | Composio, Playwright |

### How it avoids invented names

*"One invented name hurts more than ten missing ones."* So the LLM is never asked to *know* anything —
only to pick things out of text FieldScout fetched:

- Every business name must literally appear in the search result / article / map entry it came from.
- Every person must appear on the company's own website **or** in a LinkedIn search result that also mentions
  the company. LinkedIn people are marked *verified* only if the profile URL contains their name (search
  engines sometimes glue two results' titles together — this catches it). Others are shown as "Check this person".
- Every fact (branches, team size, city) needs a quote that is found again in the page text, or it is discarded.
- If no real person can be traced, the contact cells stay **empty** rather than guessed. Emails are only ones
  published on the site; guessing `firstname@domain` is off by default.

## Setup (10 minutes)

Requirements: Python 3.10+, Windows/macOS/Linux.

```bash
git clone https://github.com/imthegoodboy/fieldscout && cd fieldscout
python -m venv .venv
.venv/Scripts/activate            # macOS/Linux: source .venv/bin/activate
pip install -e .
playwright install chromium       # only needed for LinkedIn sending
cp .env.example .env              # then fill it in (see below)
fieldscout doctor                 # checks every key and connection
```

| Setting in `.env` | Needed for | How to get it |
|---|---|---|
| `MISTRAL_API_KEY` | research (required) | console.mistral.ai → API keys |
| `COMPOSIO_API_KEY` | sending email | app.composio.dev → Settings → API key. Then run `fieldscout connect-gmail` and approve Gmail access in the browser. |
| `SENDER_NAME`, `SENDER_TITLE`, `SENDER_PHONE` | signature in messages | you |
| `TEST_MODE=true`, `TEST_EMAIL`, `TEST_LINKEDIN_URL` | safe demo | your own (or a friend's) email and LinkedIn profile. **While test mode is on, nothing reaches a business.** |
| `GOOGLE_SERVICE_ACCOUNT_FILE`, `SHEET_SHARE_WITH` | Google Sheet export | Google Cloud → enable Sheets + Drive API → create service account → JSON key → save as `secrets/service-account.json`. Either share an existing sheet with the service account's email and set `GOOGLE_SHEET_ID`, or leave it empty and FieldScout creates one and shares it with `SHEET_SHARE_WITH`. |
| LinkedIn | sending DMs | `fieldscout linkedin-login` opens a browser; log in once, the session is saved in `data/linkedin_browser/`. |
| `EMAIL_PROVIDER=smtp` + `SMTP_USER`/`SMTP_PASSWORD` | alternative to Composio | Gmail → App passwords |

## Running it for a new industry or city

```bash
fieldscout industries                                   # 7 profiles ship with it
fieldscout run "Scientific Labs" "Hyderabad" -n 50
fieldscout run "Dental labs" "Pune"                     # unknown industry: profile drafted + saved, then the run continues
```

Everything that is specific to an industry, a city, the sender or the offer lives in `config/`, not in code:

- `config/industries/*.yaml` — sub-types (with how valuable their footage is), search phrases, OpenStreetMap tags, recordable tasks, decision-maker titles, exclusions, worker-estimate heuristic.
- `config/cities.yaml` — metro regions split into areas (Delhi NCR → Delhi, Gurugram, Noida, Ghaziabad, Faridabad). Any other city works without an entry.
- `config/org.yaml` — who you are, the ask, what makes a good fit, rules every message must follow.
- `config/agent.yaml` — models, search budget, scoring weights, priority thresholds, follow-up sequence, daily limits, send window.
- `config/linkedin.yaml` — LinkedIn UI labels/selectors (LinkedIn changes them; fix here, not in code).

## Outreach and follow-ups

Default sequence (edit in `config/agent.yaml`):

| Day | Channel | Message |
|---|---|---|
| 0 | Email | Opening email |
| 0 | LinkedIn | Connection request with a ≤300-character note |
| 3 | Email | Short follow-up in the same thread |
| 6 | LinkedIn | Follow-up DM (only once they've accepted) |
| 10 | Email | Polite close-the-loop |

It stops the moment someone replies, says "not interested"/"stop", or the email bounces. `fieldscout mark <id> replied`
handles replies that came by phone or WhatsApp. Schedule `fieldscout followup` daily (Windows Task Scheduler or cron).

Deliverability and account safety: plain-text emails with no links or attachments, personalised bodies, opt-out
line, 40 emails/day and 15 LinkedIn actions/day by default, 40–90 s random gaps, sending only 9:00–19:00 IST
Mon–Sat, human-like typing and pauses in the browser, and it refuses to send a blank invite if LinkedIn's note
quota is used up.

## The web app

`fieldscout web` → http://127.0.0.1:8765. Start a run, watch each stage live, open any business to see why the
agent trusts it (checks and sources), edit the drafted messages (the row is marked "Edited by hand"), tick
"Checked by you", send its first email + LinkedIn note, and follow every send and reply on the Outreach tab.
The Rejected tab shows what was thrown out and why.

## Cost and speed

A 50-business run makes roughly 300–450 Mistral calls (mostly Mistral Small) and ~250 free searches:
about **$0.30–$1.00** and **25–45 minutes** (search rate limits dominate). Everything is cached and resumable
(`fieldscout resume <run>`). For 500 businesses raise `discovery.max_search_queries` and `enrich.max_companies`,
add a paid search key (Serper) to lift rate limits, and run cities in parallel.

## Project layout

```
fieldscout/
  pipeline.py      orchestration, resume, export rows
  discover.py      search + articles + OpenStreetMap → candidate pool
  research.py      website reading, LinkedIn people + company size, contact choice
  qualify.py       LLM fit scoring, deterministic evidence/contactability, ranking
  compose.py       message sequence writer with checks
  verify.py        all non-LLM verification rules
  outreach/        email.py (Composio/SMTP), linkedin.py (Playwright), sequencer.py
  web/             FastAPI app + static UI
config/            everything you'd change per industry/city/org
tests/             pytest
```

## Credits

Built with Claude Code; the LinkedIn sender, exporter and six of the industry profiles were drafted by Mistral
Vibe sub-agents and reviewed. MIT licence.
