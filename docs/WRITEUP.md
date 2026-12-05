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
(owner/founder for small firms, operations/service head for large ones) from the people found, and rules make sure the
main contact holds a role that can approve a visit.

## 2. How I checked it

Rule zero: the model never answers from memory, and nothing is kept unless it can be traced to a fetched page.

**Automatic checks (every row).** 487 unique businesses were found; the top 150 by pre-score were queued and 90 read
in depth. Code rejected 25 of those: 20 for fit (training institutes, pure sellers, an architecture firm sharing a
brand name) and 5 with no independent proof. Every business in the sheet has a live website that shows its name, a
map listing, or a LinkedIn company page; the *Agent verification* column says which. Every person in the sheet appears
on the business's own site or in a LinkedIn result that the model had to quote and code re-checked.

**My review of the 50 the agent first produced** (I read every row and opened the pages behind anything that looked
off):

| | Rows | What |
|---|---|---|
| Right first time | 42 | Business, type, size estimate and contact (or honest blank) all held up. |
| Fixed | 3 | LappyLane: "contact" was a customer testimonial ("Software Engineer") → removed. Service Clone: contact was a technician → kept only as backup. "Medical Equipment Service Center" was a page title → renamed to the business name on its site, Medi Home Care (marked *Edited by hand*). |
| Removed | 5 | Samsung Service Centers and Bosch Car Service (brand directories, corporate approvals); myTVS (JavaScript-only site, size unreadable, "1 site, 5 workers" unsupported); "Bike Service Center Dwarka" (page says it is now Ride N Repair, already listed); Bio Medical Solution (site is part template text: "lorem ipsum", a "John Doe" team member, and sells lab equipment rather than repairing it). |

The next five qualified businesses moved up to fill the list. **How I caught them:** implausible numbers for a known
brand, contact titles that can't approve a visit, page titles used as names, and template text on the site. Each
catch became a rule in code so the next run doesn't repeat it: placeholder names are rejected, the main contact must
hold a deciding role (a verified person with no stated role is allowed but flagged "role not stated in source"), and a
LinkedIn headline must contain the full business name (this caught "Service Clone" being matched to someone building
robots at a company called "Clone").

**Honest gap:** only 16 of the 50 have a named, verified decision-maker. Small repair shops rarely list owners
online, and free search engines rate-limited the LinkedIn lookups. The other 34 have a published email (39 of 50) or
phone (44 of 50); their first channel is email or phone/WhatsApp. *Checked by you* stays "No" until I phone or visit.

## 3. Outreach

**Sending.** Email goes through the sender's own Gmail via Composio (`GMAIL_SEND_EMAIL`, follow-ups with
`GMAIL_REPLY_TO_THREAD` in the same thread); replies are detected by reading the thread. LinkedIn goes through the
sender's own logged-in browser (Playwright): a connection request with the note, or a DM if already connected.
`TEST_MODE=true` redirects every message to my own inbox and LinkedIn while recording the intended recipient.

**Opening email** (written by the agent for #2 NewAgain, a 12-city device refurbisher; Co-Founder & CEO found on LinkedIn):

> **Subject:** Record your refurbishment work for AI training
>
> Rajnish,
> We pay businesses to record their hands-on work—like RAM upgrades or device polishing—with a small cap-mounted
> camera. Work continues as usual, no setup needed. Could we schedule a 10-minute call this week?
>
> imthegoodboy, Partnerships, Human Archive (https://humanarchive.ai)
> Reply 'no' and I won't follow up.

**LinkedIn note** (≤300 characters):

> Rajnish, we pay to record your team's refurbishment work (e.g., diagnostics, polishing) with a cap camera.
> No disruption. Quick call this week?

**Follow-ups.** Day 0 email + LinkedIn note; day 3 email follow-up in-thread; day 6 LinkedIn DM (only once
accepted); day 10 polite close. It stops on any reply, an opt-out phrase ("not interested", "stop"…), a bounce, or
`fieldscout mark <id> replied` for replies by phone/WhatsApp. `fieldscout followup` runs daily.

**Spam and blocks.** Plain text, no links or attachments, personalised first lines, an opt-out line, sending from a
real Gmail account (SPF/DKIM handled by Google), 40 emails/day, 40–90 s random gaps, 9:00–19:00 IST Mon–Sat. LinkedIn:
15 actions/day, human-like typing and pauses, stays on the user's own machine and IP, and never sends a blank invite
when the note quota is used up.

## 4. Numbers

| | Delhi NCR repair run |
|---|---|
| Wall-clock time | 54 min start to sheet (including two restarts while I tuned search); ~35–40 min for a clean run: discovery ~18, research of 90 businesses ~13, scoring and writing ~8 |
| Model cost | **$0.20** for 376 Mistral calls (mostly Mistral Small); search is free; Composio and Vercel free tiers |
| Output | 50 ranked (19 High, 31 Medium), 275 drafted messages, Google Sheet + XLSX + CSV |

**Expected results from 50** (cold outreach to owner-run Indian SMBs with a paid offer; email alone underperforms, so
I count the phone/WhatsApp follow-up the sheet sets up): **8–12 replies** (16–24%), **4–6 calls**, **2–3 confirmed
visits** in the first two weeks. The 19 High-priority rows (chains, refurbishers, medical-equipment repair) should
produce most of them.

**500?** Yes. Discovery and research scale linearly: ~7 businesses a minute with free search, so 500 researched takes
about 75–90 minutes and roughly $2 of model calls. The limits are free-search rate limits (fix: a $50 Serper plan, or
run cities in parallel) and sending (40 emails and 15 LinkedIn actions a day per account: 500 first touches take
about 2 weeks per inbox, so add inboxes or lean on phone/WhatsApp).

## 5. What's left

**Still needs a person:** confirming the top rows by phone or a quick visit (the agent can't tell if a shop still
operates the way its site says); calls and WhatsApp, which convert far better than email for Indian SMBs and which the
agent only prepares (phone numbers, first channel); negotiating dates and pay; logging into LinkedIn once.

**With one more week I would:** (1) add a phone/WhatsApp step (WhatsApp Business API template + call list with talking
points), since owners of repair shops answer WhatsApp before email; (2) add Google Places/Justdial listing data for review
counts and opening hours as a better size signal than the current heuristic; (3) add a paid search API so 500
businesses run in under an hour without free-engine rate limits; (4) learn the score weights from which businesses
actually reply and agree.
