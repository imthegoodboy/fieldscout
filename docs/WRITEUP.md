# FieldScout: BD agent write-up

**Industry:** Repair and Servicing (mobile/electronics, appliances, two-wheeler and car workshops, refurbishers,
medical-equipment repair). **City:** Delhi NCR (Delhi, Gurugram, Noida, Ghaziabad, Faridabad).
**Agent:** github.com/imthegoodboy/fieldscout · **Showcase:** fieldscout-woad.vercel.app (password `fieldscout-demo`, read-only)

Why repair: the work is skilled and hands-on (board-level soldering, engine and brake work, appliance servicing),
it happens all day with real workers, chains and service centres have many technicians across branches, and most are
owner-run, so one person can say yes this week.

## 1. How it works

`fieldscout run "<industry>" "<city>"` (or the web app) runs seven stages; every stage writes to SQLite, so a run can be
stopped and resumed.

1. **Profile.** Loads `config/industries/<industry>.yaml`: sub-types weighted by how good their footage is, search
   phrases, OpenStreetMap tags, decision-maker titles, exclusions. A new industry gets a profile drafted by the LLM and
   saved for review, so nobody has to edit code.
2. **Discover.** ~60 web searches spread across sub-types × areas × phrasing (free `ddgs` meta-search: Yahoo, Bing,
   Google, DuckDuckGo), "top 10" list articles opened and read, and mapped places from OpenStreetMap (Nominatim +
   Overpass). Mistral Small only labels results and copies names out of them.
3. **Research** (top ~90 by a cheap pre-score). Finds the official site, reads home/about/team/contact/branch pages,
   extracts branches, team size, services and named staff, each with an exact quote. Searches
   `site:linkedin.com/in "<company>" Founder OR Owner OR …` for decision-makers and the LinkedIn company page for an
   employee range. Emails and phones come only from what the business publishes.
4. **Qualify.** Mistral Medium scores hands-on skill, scale and decision speed from the collected evidence only,
   estimates hands-on workers (published number, else branches × technicians-per-branch heuristic, stating which),
   and lists 2–3 recordable tasks. Code adds contactability (verified person, LinkedIn, email, phone) and evidence
   (live site, name on site, map listing, independent sources).
5. **Rank.** Score = 30% hands-on skill + 25% scale + 20% decision speed + 15% contactability + 10% evidence
   (weights in `config/agent.yaml`). High ≥70, Medium ≥50. A final pass writes "why it beats the others".
6. **Write.** One call per business writes the opening email, a LinkedIn note (≤300 chars), a follow-up email, a
   LinkedIn follow-up and a closing email from `config/org.yaml` rules; drafts are checked for length and placeholders.
7. **Export.** Google Sheet (via Composio, no Google Cloud setup), XLSX and CSV with every column in the brief.

**Picking the right person.** Candidates come from the company's own site (must have a staff title, so testimonials
are excluded) and LinkedIn search results. The model must quote the words in that person's own result that tie them to
the business, and code re-checks the quote. A person is *verified* when the quote checks out and the profile URL
contains their name; otherwise they are flagged "check by hand". The LLM then picks primary and backup by authority
(owner/founder for small firms, operations/service head for large ones), choosing only from verified candidates' ids.

## 2. How I checked it

Rule zero: the model never answers from memory, and nothing is kept unless it can be traced to a fetched page.
TBD_CHECK

## 3. Outreach

**Sending.** Email goes through the sender's own Gmail via Composio (`GMAIL_SEND_EMAIL`, follow-ups with
`GMAIL_REPLY_TO_THREAD` in the same thread); replies are detected by reading the thread. LinkedIn goes through the
sender's own logged-in browser (Playwright): a connection request with the note, or a DM if already connected.
`TEST_MODE=true` redirects every message to my own inbox and LinkedIn while recording the intended recipient.

TBD_MESSAGES

**Follow-ups.** Day 0 email + LinkedIn note; day 3 email follow-up in-thread; day 6 LinkedIn DM (only once
accepted); day 10 polite close. It stops on any reply, an opt-out phrase ("not interested", "stop"…), a bounce, or
`fieldscout mark <id> replied` for replies by phone/WhatsApp. `fieldscout followup` runs daily.

**Spam and blocks.** Plain text, no links or attachments, personalised first lines, an opt-out line, sending from a
real Gmail account (SPF/DKIM handled by Google), 40 emails/day, 40–90 s random gaps, 9:00–19:00 IST Mon–Sat. LinkedIn:
15 actions/day, human-like typing and pauses, stays on the user's own machine and IP, and never sends a blank invite
when the note quota is used up.

## 4. Numbers

TBD_NUMBERS

## 5. What's left

**Still needs a person:** confirming the top rows by phone or a quick visit (the agent can't tell if a shop still
operates the way its site says); calls and WhatsApp, which convert far better than email for Indian SMBs and which the
agent only prepares (phone numbers, first channel); negotiating dates and pay; logging into LinkedIn once.

**With one more week I would:** (1) add a phone/WhatsApp step (WhatsApp Business API template + call list with talking
points), since owners of repair shops answer WhatsApp before email; (2) add Google Places/Justdial listing data for review
counts and opening hours as a better size signal than the current heuristic; (3) add a paid search API so 500
businesses run in under an hour without free-engine rate limits; (4) learn the score weights from which businesses
actually reply and agree.
