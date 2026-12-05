# FieldScout: BD agent write-up

**Industry:** Repair and Servicing. **City:** Delhi NCR (Delhi, Gurugram, Noida, Ghaziabad, Faridabad).
**Agent:** github.com/imthegoodboy/fieldscout · **Showcase:** fieldscout-woad.vercel.app (password `fieldscout-demo`, read-only).
Why repair: skilled hands-on work all day (board-level soldering, engine and brake work, appliance servicing), many
technicians across branches, and mostly owner-run, so one person can say yes this week.

## 1. How it works

`fieldscout run "<industry>" "<city>"` (or the web app) runs seven resumable stages:

1. **Profile**: loads `config/industries/<industry>.yaml` (sub-types weighted by footage value, search phrases, map tags,
   decision-maker titles, exclusions). A new industry gets a profile drafted by the LLM and saved for review: no code changes.
2. **Discover**: ~60 searches across sub-types × areas × phrasing (free `ddgs`: Yahoo, Bing, Google, DuckDuckGo), "top 10"
   articles, and mapped places from OpenStreetMap. Mistral Small only labels results and copies names out of them.
3. **Research** (top ~90 by a cheap pre-score): reads home/about/team/contact/branch pages and extracts branches, team
   size, services and named staff, each with an exact quote; searches `site:linkedin.com/in "<company>" Founder OR Owner…`
   and the LinkedIn company page. Emails and phones only as published by the business.
4. **Qualify**: Mistral Medium scores hands-on skill, scale and decision speed from that evidence only, estimates workers
   (published number, else branches × technicians, saying which) and lists 2–3 recordable tasks. Code scores
   contactability and evidence.
5. **Rank**: 30% skill + 25% scale + 20% decision speed + 15% contactability + 10% evidence (`config/agent.yaml`);
   High ≥70, Medium ≥50; a final pass writes "why it beats the others".
6. **Write**: opening email, LinkedIn note (≤300 chars), follow-up email, LinkedIn follow-up, closing email, from the rules in `config/org.yaml`.
7. **Export**: Google Sheet (via Composio), XLSX, CSV.

**The right person:** candidates come from the company's own site (staff titles only, so testimonials are dropped) and
LinkedIn results, where the model must quote the words tying the person to the business and code re-checks the quote.
*Verified* = quote checks out and the profile URL contains their name. The main contact must hold a role that can approve
a visit; the best published email (leadership or general inbox, never grievance/support) is chosen.

## 2. How I checked it

The model never answers from memory: a business or person is kept only if its name is on a page the agent fetched.
487 businesses were found, 90 read in depth; code rejected 20 for fit (training institutes, pure sellers, a same-name
architecture firm) and 5 for lack of proof. Every row says how it was verified. I then read all 50 and opened the
pages behind anything odd:

| | Rows | |
|---|---|---|
| Right first time | 42 | business, type, size and contact (or honest blank) held up |
| Fixed | 3 | LappyLane's "contact" was a customer testimonial → removed; Service Clone's contact was a technician → backup only; a page title renamed to the real name, Medi Home Care (*Edited by hand*) |
| Removed | 5 | Samsung and Bosch service directories (corporate approvals); myTVS (unreadable site, unsupported "1 site"); a duplicate of Ride N Repair; Bio Medical Solution (template site with "lorem ipsum" and "John Doe", sells equipment) |

The next five qualified businesses filled the gaps. I caught them through implausible numbers, titles that can't
approve a visit, page titles used as names, and template text. Each catch is now a rule in code (placeholder names
rejected, deciding role required, full business name required in LinkedIn headlines; that last one caught "Service
Clone" matched to someone building robots at a company called "Clone"). **Gap:** only 16 of 50 have a named, verified
decision-maker (small shops rarely list owners; free search rate-limited LinkedIn lookups). The rest have a published
email (39/50) or phone (44/50). *Checked by you* stays "No" until I call or visit.

## 3. Outreach

Email goes out through my own Gmail via Composio (`GMAIL_SEND_EMAIL`; follow-ups in the same thread); replies are
detected by reading the thread. LinkedIn goes out from my own logged-in browser (Playwright): a connection note, or a DM
once connected. `TEST_MODE` sends everything to me while recording the intended recipient.

**Opening email** (agent-written, #2 NewAgain, Co-Founder & CEO from LinkedIn), subject *Record your refurbishment work for AI training*:

> Rajnish,
> We pay businesses to record their hands-on work—like RAM upgrades or device polishing—with a small cap-mounted
> camera. Work continues as usual, no setup needed. Could we schedule a 10-minute call this week?
> imthegoodboy, Partnerships, Human Archive (https://humanarchive.ai) · Reply 'no' and I won't follow up.

**LinkedIn note:** *Rajnish, we pay to record your team's refurbishment work (e.g., diagnostics, polishing) with a cap camera. No disruption. Quick call this week?*

**Follow-ups:** day 3 email, day 6 LinkedIn DM (only if accepted), day 10 close; stops on any reply, an opt-out phrase,
a bounce, or `fieldscout mark <id> replied`. **Spam and blocks:** plain text, no links or attachments, opt-out line,
real Gmail (SPF/DKIM), 40 emails/day with 40–90 s gaps, 9:00–19:00 IST; LinkedIn 15 actions/day, human-like pauses,
on my own machine and IP, never a blank invite.

## 4. Numbers

**One run:** 54 min wall-clock including two restarts while tuning search (~35–40 min clean: discovery 18, research 13,
scoring and writing 8); **$0.20** for 376 Mistral calls; search, Composio and Vercel free. Output: 50 ranked (19 High,
31 Medium), 275 drafted messages.
**Expected from 50** (owner-run SMBs, paid offer, with the phone/WhatsApp follow-up the sheet prepares): 8–12 replies,
4–6 calls, 2–3 confirmed visits in two weeks, mostly from the 19 High rows.
**500?** Yes: ~7 businesses/min, so ~75–90 min and ~$2. Limits are free-search rate limits (a $50 Serper plan or
parallel cities fixes it) and sending caps (500 first touches ≈ 2 weeks per inbox, so add inboxes or lean on phone).

## 5. What's left

**Needs a person:** confirming top rows by phone or visit, calls and WhatsApp (they convert far better than email
here; the agent only prepares them), agreeing dates and pay, and logging into LinkedIn once.
**With one more week:** (1) a WhatsApp/call step with templates and talking points; (2) Google Places/Justdial data
(reviews, hours) for better size estimates; (3) a company-registry director lookup to name owners of small shops;
(4) a paid search API for 500+ runs; (5) learn score weights from who actually replies.
