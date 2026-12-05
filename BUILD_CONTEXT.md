# ApplyBot v2.1: Build Context, Keys and Test Run

Dec 3, 2026 · @Sathwik Nandala

## Outcome and ground rules

ApplyBot finds fresh, India-eligible APM / AI PM roles at good-paying, stable companies, then builds a review-ready outreach packet for each role you pick. You review, send and reply. The pipeline never sends and never replies.

**v1 outcome:** by the end of week 1, discovery and scoring run daily without you, one real company has gone from posting to a packet you would send tonight, and your phone alerts you when something breaks.

**Non-negotiables. A builder must never break these:**

- You send everything. No auto-send, no auto-reply, no reply drafts. LinkedIn is manual only.
- Cost stays ₹0 beyond the Claude subscription. Never add a card. Alert before any free tier asks for a card or a tier change.
- No NxtWave data, metrics or screenshots anywhere. Personal accounts and devices only.
- Every claim about a company has a dated public source, or it is labelled a hypothesis. Never state company internals as fact.
- Every deck and prototype carries: "Unofficial concept by Sathwik. Not affiliated with {company}."
- Secrets live only in GitHub Actions secrets or a local `.env` that git ignores. Never in Notion, prompts, chat or git.
- Nothing is silently dropped. A failed item goes to a Needs attention queue.
- Outreach limits: max 2 contacts per company, sequenced. At most 15 cold emails a day. Plain text, no tracking pixels.

## What gets built: v1 architecture

Three workers share one home, Notion. GitHub Actions does the mechanical work. Claude scheduled tasks do the thinking work. Healthchecks.io watches both.

| Stage | Picked tool | Fallback | Runs in |
| --- | --- | --- | --- |
| Discover (ATS boards) | Greenhouse / Lever / Ashby public JSON, every 2h | none needed, no keys | GitHub Actions |
| Discover (remote roles) | Himalayas API, once a day | RemoteOK | GitHub Actions |
| Discover (alerts) | Job-alert emails in Gmail, parsed by Sweep | manual paste into Jobs | Claude task |
| Hard gates | Python rules from Control settings | none | GitHub Actions |
| Scoring (100 pts) | Groq gpt-oss-120b, batches of 8 | Gemini Flash, then leave "Unscored" for Claude Sweep | GitHub Actions |
| Company research S0–S3 | Claude web search | manual | Claude task |
| Contacts | Team pages + manual LinkedIn view + Hunter free | manual only | Claude task + you |
| Ideas, MVP, QA S4–S7 | Claude (Opus for Tier A) | none | Claude task |
| Deck | Marp Markdown to PDF / PPTX / PNG | none | GitHub Actions |
| Prototype | GitHub Pages | Vercel Hobby only if a live AI call is needed | GitHub Actions |
| Outreach + speech paper S8–S9 | Claude | none | Claude task |
| Review queue, control panel, health | Notion | none | Notion |
| Dead-man checks | Healthchecks.io | none | external |
| Push alerts | ntfy + Claude app push | email | GitHub Actions |

**Why the split:** Claude cloud sessions can only reach package registries and GitHub. A script that calls Groq, Hunter, ntfy or Healthchecks must run in GitHub Actions. Claude tasks reach Notion, Gmail and Drive through connectors.

**Who watches whom:**

- Every Claude task writes a row to Notion Runs when it starts and ends.
- A GitHub Actions watchdog (hourly) reads Runs and the Jobs queue. If a task is silent past its window or items are stuck beyond `health.stuck_hours`, it sends a ntfy alert.
- Every GitHub Actions job pings its own Healthchecks check. If a ping is missing, Healthchecks alerts your phone.

**Cadence:**

- Discovery: every 2 hours. Himalayas: daily.
- Sweep (Gmail alerts, replies, control requests, digest): 08:00 and 20:00 IST.
- Packet builder: about 3 times a day, only for jobs you marked Approved.
- Weekly review and AI Capabilities Brief: Sunday, on Opus.
- Backup of Notion to the repo: nightly.

**Human gates, never automated:** approving a job, verifying contacts, approving the packet, sending, replying.

## Where each piece lives, and where to build

**Build location:** Claude Code on your laptop, working inside a local clone of the private GitHub repo `applybot`. Claude Code writes the code, you push, GitHub Actions runs it. Nothing runs on your laptop in production, so closing it never stops the pipeline.

| Piece | Home | What it holds |
| --- | --- | --- |
| Code and config | GitHub private repo `applybot` | scripts, prompts, templates, workflows, `config/defaults.yaml`, nightly Notion backup |
| State | Notion workspace "ApplyBot" | Jobs, Control, Requests, Runs, Tools databases, review queue, control panel, health view, weekly review page |
| Thinking work | Claude Project "ApplyBot" + scheduled tasks | stage prompts S0–S9, C1, H1, Sweep, Packet builder, Weekly review |
| Secrets | GitHub Actions secrets | `NOTION_TOKEN`, `GROQ_API_KEY`, `GEMINI_API_KEY`, `HUNTER_API_KEY`, `HC_*`, `NTFY_TOPIC` |
| Alerts | Healthchecks.io + ntfy app on your phone | dead-man checks, failure pushes |
| Published artifacts | GitHub Pages (same repo, `/docs`) | prototypes and demo pages linked in emails |

**Why nothing lives on a server:** Oracle's free tier is shrinking and reclaims idle instances. Every piece above is a managed service with a free tier, and all state is in Notion plus a nightly copy in git, so losing any one service costs you hours, not the project.

**Repo layout:**

- `/prompts` holds S0–S9, C1 and H1 as `.md` files.
- `/scripts` holds `discover.py`, `notion_io.py`, `score.py`, `backup.py`.
- `/config` holds `defaults.yaml` and `profile.md` (your background, proof-of-work, target roles).
- `/templates` holds `deck.md`, `teardown.md` and `components/`.
- `/.github/workflows` holds `discover.yml`, `watchdog.yml`, `render.yml`, `backup.yml`, `eval.yml`.
- `.env.example` lists every variable name with no values. `.env` is git-ignored.

**Claude Project setup:** create a Project named "ApplyBot". Add `profile.md` and the prompts as project files. Connect Gmail, Notion, Drive, Calendar and GitHub. Scheduled tasks are created from inside the Project, so each task starts with the same context.

## Accounts and keys, segregated

The test run needs 5 accounts and 5 secrets. Everything else waits. Create them in this order, because each later one needs the one before.

### A. Needed for the test run (T0–T6)

| # | Account / key | Where to get it | Stored as | Used by |
| --- | --- | --- | --- | --- |
| 1 | GitHub private repo `applybot` | github.com, new private repo | built-in `GITHUB_TOKEN` (nothing to copy) | all workflows |
| 2 | Notion internal integration | notion.so/profile/integrations, create "ApplyBot", then share each of the 5 databases with it (··· menu, Connections) | `NOTION_TOKEN` + 5 database IDs as `NOTION_DB_JOBS`, `NOTION_DB_CONTROL`, `NOTION_DB_REQUESTS`, `NOTION_DB_RUNS`, `NOTION_DB_TOOLS` | scripts |
| 3 | Groq API key | console.groq.com, API Keys | `GROQ_API_KEY` | scoring |
| 4 | Healthchecks.io account + one check per job | healthchecks.io, create checks `discover`, `watchdog`, `backup`; copy each ping URL | `HC_DISCOVER`, `HC_WATCHDOG`, `HC_BACKUP` | dead-man alerts |
| 5 | ntfy topic | no account. Pick a long random topic name, install the ntfy app, subscribe | `NTFY_TOPIC` | push alerts |
| 6 | Claude (your subscription) | already have | no key | Project + scheduled tasks |

Claude connectors to switch on: Gmail, Notion, Google Drive, Google Calendar, GitHub.

### B. Needed soon, not for the first test

| Account / key | When | Stored as |
| --- | --- | --- |
| Gemini API key (Google AI Studio) | turn on before the Groq limit change on 14 Dec 2026. Fallback scoring only, public posting text only, because free-tier prompts may be used to train Google models | `GEMINI_API_KEY` |
| Hunter free (50 credits a month) | contacts stage. In the first test, find contacts by hand | `HUNTER_API_KEY` |
| Himalayas free key (optional) | only if daily calls hit 429 | `HIMALAYAS_KEY` |

### C. No key needed

Greenhouse, Lever and Ashby public boards. Himalayas API (open). RemoteOK. GitHub Pages. Claude web search.

### D. Not in v1. Do not create these

Tavily, Exa, Firecrawl (Claude web search covers it). Apollo, Prospeo (unverified, Hunter is enough). Telegram. Langfuse. SerpApi, JSearch. n8n and Oracle (only revisit n8n on a GCP e2-micro if Actions limits bite). Any paid plan.

### E. Secret handling rules

- Add secrets in GitHub: repo Settings, Secrets and variables, Actions, New repository secret. Use the exact names above.
- Local development uses a `.env` file. Confirm `.gitignore` lists `.env` before the first commit.
- Never paste a key into Notion, a prompt, a Claude chat or a commit. If one leaks, rotate it the same day.
- Record each key's expiry or renewal date in the Notion Tools database.
- Rotate nothing on a schedule. Rotate on leak, or when Tools shows "Credential expired".

## Test run T0–T6, with pass criteria

Run in order. Do not start a step until the one before passes. Total time: about one weekend day.

**Goal of the test run:** prove one job travels from a public posting to a packet you would send, with alerts working, before you trust the pipeline unattended.

| Step | What you do | Pass criteria |
| --- | --- | --- |
| T0 Accounts and keys | Create the accounts in section 4A. Add all 5 secrets in GitHub. Run a `smoke.yml` workflow that calls Notion, Groq, Healthchecks and ntfy once each | All four calls return OK. Your phone gets one "smoke test" push. No secret appears in the workflow log |
| T1 Notion write | Run the workflow in dry-run mode | A row appears in Runs with Status OK, Items 0, and the correct start and end times |
| T2 Discover, dry-run | Point at 3 boards (one each Greenhouse, Lever, Ashby) with `pipeline.mode = dry` | Log shows jobs fetched per board, gate pass and fail counts, and zero writes to Jobs |
| T3 Discover, live | Switch to live on about 5 boards. Run twice | Jobs rows created with Dedup key, Posted date and Geo. Second run creates 0 duplicates. Jobs older than 21 days are not created |
| T4 Scoring | Score 5 real postings | Each returns valid JSON with Score, Tier and Score why. With `GROQ_API_KEY` blank, scoring falls back to Gemini. With both blank, rows are left "Unscored", Status Needs attention, and a Tools row shows the failure |
| T5 Health and control | (a) Stop the discover job for longer than its schedule. (b) Set `pipeline.paused = true` and trigger a run. (c) Set `cost.allow_paid = false` and confirm no paid call exists | (a) Healthchecks alerts your phone within its grace period. (b) Run logs Skipped and writes nothing. (c) No paid endpoint is reachable from the code |
| T6 One real job end to end | Pick one Tier A or B job in Notion, set Decision to Approved. Let the Packet builder run S0–S9 | Packet stored under the Jobs row: brief, pain points, root cause, ideas, MVP and eval table, deck PDF, prototype link, email, LinkedIn message, speech paper. S7 QA returns PASS. Every company claim has a dated source. You would send this packet tonight with only small edits |

**Overall pass:** all seven steps pass, and the alert and pause behaviours in T5 work on the first try.

**If a step fails:** fix it in place, then rerun that step and every step after it. Do not skip ahead.

**After the test run:** leave `pipeline.mode = live` with 20 boards, watch Runs and Tools for 3 days, then add boards gradually.

## Notion schemas and config defaults

Create these 5 databases inside one Notion page called "ApplyBot". Property names must match exactly, because scripts read them by name. Extend your existing "Job Applications" database into Jobs instead of starting a new one.

**Jobs**

- Title (title): role at company
- Status (select): New, Shortlisted, Approved, Building, Review, Ready to send, Sent, Replied, Closed, Needs attention, Skipped
- URL (url), Posted (date), Found at (date), Geo (text), Pay raw (text), Size (select: <200, 200+)
- Score (number), Score why (text), Tier (select: A, B, C)
- Decision (select: Approve, Skip, Hold), Feedback (text), Redo stage (select: S0 to S9)
- Packet (url), Artifact (url), Contacts (text), Follow-up due (date)
- Dedup key (text, format `ats:company:job_id`), Attempts (number), Error (text)

**Control**

- Key / Rule name (title), Type (select: Setting, Directive), Value (text), Value type (select: bool, number, text, list)
- Scope (select: global, stage, company), Stages (multi-select), Company (text), Active (checkbox)
- Previous value (text), Updated (date)

**Requests**

- Instruction (title), Status (select: New, Proposed, Approved, Applied, Rejected, Reverted)
- Proposed change (text), Before (text), After (text), Applied at (date), Revert (checkbox)

**Runs**

- Run (title), Job (relation to Jobs), Started (date), Ended (date), Status (select: OK, Warn, Fail, Skipped)
- Items in (number), Items out (number), Errors (text), LLM fallback used (checkbox), Notes (text)

**Tools**

- Tool (title), Status (select: Up, Degraded, Rate-limited, Down, Credential expired)
- Used (number), Limit (number), Period (select: day, month), % used (formula: Used / Limit)
- Credential expires (date), Last success (date), Last error (text), Last alerted (date)

**Views to create:** Jobs by Status (board), Review queue (Status = Review), Needs attention, Today's digest, Tools health (sorted by % used), Requests awaiting approval.

### `config/defaults.yaml` (seed values; Notion Control overrides these)

```yaml
pipeline:
  paused: false
  mode: live            # live | dry
stage:
  paused: []
target:
  roles: [associate product manager, apm, product associate, ai product manager, product analyst]
  geos: [Hyderabad, India-remote, Worldwide, US-remote-India-OK]
  block_keywords: [senior, staff, principal, lead, "5+ years"]
  block_companies: []
  max_posting_age_days: 21
pay:
  floor_inr_lpa: 12
  unknown_policy: neutral   # unknown pay is never auto-dropped
tiers:
  thresholds: {A: 80, B: 65, C: 50}
volume:
  weekly: {A: 1, B: 3, C: 10}
cooldown:
  days: 60
contacts:
  max_per_company: 2
health:
  stuck_hours: 24
alerts:
  quiet_hours_ist: "23:00-07:30"
cost:
  allow_paid: false
sources:
  ats_boards: []   # format: greenhouse:slug, ashby:slug, lever:slug
```

**Scoring (100 points):** role fit 30, pay 20, stability 20, AI relevance 15, proof-of-work leverage 15. **Hard gates before scoring:** location eligible, 0 to 3 years, not an edtech competitor of NxtWave, 60-day cooldown clear, posted within 21 days with a live apply link.

## Stage prompts S0–S9, control intake, digest

Each stage is one `.md` file in `/prompts`. Each file has the same 4 parts: **Role**, **Input** (what the stage reads from the Jobs row and previous stages), **Rules**, **Output** (exact fields). Every stage reads `profile.md` and the Control settings first, and writes its output back to the Jobs row.

**Rules shared by every stage:**

- Cite a dated public source for every company fact. Unsourced claims are labelled "hypothesis".
- Never invent metrics, customers, internal tools or people.
- If input is missing, return `status: needs_attention` with the reason. Never guess.
- Output is concise. Short sentences. No filler.

| Stage | Job | Output | Stop rule |
| --- | --- | --- | --- |
| S0 Fit gate | Check the posting against hard gates and your profile | JSON: `fit` (pass/fail), `reasons`, `flags` | Fail stops the packet. Status Skipped |
| S1 Brief | One-page company brief: what they sell, who pays, stage, funding, team size, recent news | Brief + go / no-go | No-go stops the packet |
| S2 Pain points | Find 3 to 5 probable product gaps from public evidence (reviews, app store, support docs, changelog, social). Check each is not already solved | List: gap, evidence link with date, confidence | Under 2 evidenced gaps stops the packet |
| S3 Root cause | For the top gap, explain the cause across product, data and process, and why the role is open now | Root-cause note | None |
| S4 Ideas | 3 to 5 solutions, scored `Total = 2I + 2E + 2D + R + F − 2G` (Impact, Evidence, Differentiation, Reach, Feasibility, Gap to ship) | Ranked table, top pick | None |
| S5 MVP | Define the smallest demo of the top idea, a 5-row eval table (input, expected, actual, pass), and a demo script of at most 90 seconds | MVP spec + script | None |
| S6 Package | Build the deck (Marp), the prototype and the one-page teardown. Glimpse first: the first slide must show the finding and the fix | Deck PDF/PPTX, prototype link | Footer on every slide: "Unofficial concept by Sathwik. Not affiliated with {company}." |
| S7 QA critic | Run in a fresh context with no memory of S1–S6. Check facts, links, tone, file size, footer. Score first-glance clarity 1 to 5 | PASS or FAIL with blockers | FAIL if any blocker, or first-glance score under 4. Returns to the named stage, max 2 retries |
| S8 Outreach | Email at most 120 words and LinkedIn note at most 280 characters, per contact. Plus two follow-ups (day 3 to 4, day 7 to 8) | Drafts only | Never writes reply drafts |
| S9 Speech paper | One page: **DO** (steps before sending), **SAY** (opening line, 3 talking points, one question to ask), **IF THEY REPLY** (likely responses and your next move), plus call prep | One-page paper | None |

**Control intake (C1):** reads new rows in Requests, decides whether the instruction is a Setting change, a scoped Directive, or a prompt edit, and writes the exact proposed change with Before and After. It never applies a change. You tick Approved, then the next Sweep applies it and stores the previous value. Ticking Revert restores it.

**Daily digest (H1):** at 08:00 and 20:00 IST, one Notion page and one push with: jobs waiting for your decision, packets ready to review, follow-ups due today, replies found in Gmail, tools above 80% quota, anything in Needs attention. If nothing needs you, it says so in one line.

**Attachment rule used by S8:** companies under 200 people get one PDF of at most 2 MB on the first email plus the demo link. Companies with 200 or more get a link only. Follow-ups never carry attachments.

**Contacts rule:** at most 2 per company, sequenced, one touch each, 60-day cooldown after the last touch.

## Build order for Claude Code

Give Claude Code this document as context. Build in this order. Each step ends with an outcome you can check. Do not start the next step until the outcome is true.

1. **Repo and secrets.** Create `applybot`, the folder layout from section 3, `.gitignore`, `.env.example`, and a `smoke.yml` workflow. *Outcome: T0 passes and your phone gets one push.*
2. **Notion layer.** Create the 5 databases and views from section 6. Write `notion_io.py` with `get_settings`, `upsert_job`, `start_run`, `end_run`, `update_tool`. *Outcome: T1 passes, a Runs row appears.*
3. **Discovery.** Write `discover.py` and `discover.yml` (cron `17 */2 * * *`, `workflow_dispatch` with a `dry_run` input, concurrency group `discover`, 15-minute timeout, Python 3.12). Flow: load settings from Notion with fallback to `defaults.yaml`, check pause, fetch boards with 3 retries (2, 4, 8 seconds), apply hard gates, dedupe on `ats:company:job_id`, write rows, ping Healthchecks. *Outcome: T2 and T3 pass.*
4. **Scoring.** Write `score.py`: batches of 8 postings, Groq first, then Gemini, then "Unscored". Output must be valid JSON or the batch is retried once, then marked Needs attention. *Outcome: T4 passes.*
5. **Health.** Write `watchdog.yml` (hourly): reads Runs and stuck Jobs, updates Tools, sends ntfy, respects quiet hours and dedupes alerts with `Last alerted`. Add the daily digest. *Outcome: T5 passes.*
6. **Claude Project and tasks.** Create the Project, upload `profile.md` and prompts, connect the 5 connectors, create scheduled tasks for Sweep, Packet builder and Weekly review. Each task writes to Runs on start and end. *Outcome: a Sweep run appears in Runs and the digest lands in Notion.*
7. **Packet build.** Write `render.yml` (Marp to PDF, PPTX, PNG) and the prototype publish step to GitHub Pages. Run one real job through S0 to S9. *Outcome: T6 passes.*
8. **Safety nets.** Write `backup.yml` (nightly Notion export committed to the repo) and `eval.yml` with 12 sample postings and 3 gold packets. *Outcome: a restore from the backup rebuilds Jobs in a scratch Notion page.*

**Idempotency rule:** every write is an upsert on the Dedup key. Running any workflow twice never creates a duplicate or a double alert.

**Failure rule:** every external call retries 3 times with backoff. After that the item goes to Needs attention with the error text, and the run continues with the next item.

**Done means:** all 8 outcomes are true, the pipeline has run untouched for 3 days, and you have reviewed one full packet from your phone.

## Facts that can change, and fixed guardrails

Free tiers move fast. The builder must treat the facts below as of 3 Dec 2026, check them before relying on them, and read limits from the Tools database rather than hard-coding them.

| Fact | Status on 3 Dec 2026 | What the pipeline does about it |
| --- | --- | --- |
| Groq free tier | Reported cut to 10 requests a minute and 100 a day from 14 Dec 2026 | Batch 8 postings per call. Alert at 80% of the daily limit. Fall back to Gemini, then "Unscored" |
| Gemini free tier | Prompts may be used to train Google models | Send only public posting text. Never send profile, contacts or drafts |
| Himalayas API | Data refreshes every 24 hours. Excess calls return 429. Terms require attribution and the apply link, and forbid redistribution to other job boards | Poll once a day. Back off on 429. Show source and apply link in Jobs |
| Cerebras free tier | Ended 21 Jul 2026 | Not used |
| GitHub Models | Retired 30 Jul 2026 | Not used |
| OpenRouter `:free` models | 50 calls a day | Later fallback only |
| Hunter free | 50 credits a month. Find costs 1, verify costs 0.5 | Use only for Tier A and B. Track in Tools |
| GitHub Actions free minutes | Limited per month on private repos | Keep runs short. Track minutes in Tools |
| Oracle free tier | Smaller allowance, reclamation risk | Not used |
| LinkedIn | User Agreement section 8.2 forbids scraping | No scraping, no automation. You view profiles by hand |

**Fixed guardrails, regardless of any change above:**

- If a free tier needs a card or a paid plan, the pipeline stops using it and alerts you. It never upgrades itself.
- A tool that is down or exhausted never blocks the rest. The affected item waits in Needs attention.
- Terms of each source are followed. If a source forbids a use, the use is dropped, not worked around.
- Prototypes use only public or invented data. No scraped private data, no real user data.
- The pipeline never contacts a company's customers or employees except the 2 chosen contacts, and only through you.

## Locked defaults

These are decided. The builder does not ask about them. You change any of them later through the Control database, not by editing code.

- **Targets:** associate PM, APM, product associate, AI PM, product analyst. 0 to 3 years. Hyderabad, India-remote, worldwide-remote, and US-remote roles open to India.
- **Pay floor:** ₹12 LPA. Unknown pay is scored neutral and never auto-dropped.
- **Freshness:** posted within 21 days, with a live apply link on the company's own ATS.
- **Exclusions:** edtech competitors of NxtWave, senior-titled roles, 60-day cooldown after any touch.
- **Tiers:** A at 80 or above, B at 65 to 79, C at 50 to 64. Below 50 is dropped and logged.
- **Weekly volume:** 1 Tier A (up to 6 hours), 3 Tier B (60 to 90 minutes each), 10 Tier C (10 minutes each). About 10 hours a week.
- **Expectation:** over 4 weeks, about 45 to 50 applications, 25 to 30 personalized emails, 3 to 6 conversations, 1 to 3 interview loops. Cold email replies run about 3 to 5%, so silence is normal and not a pipeline failure.
- **Contacts:** 2 per company, sequenced. Plain text email, no tracking pixels.
- **Alerts:** quiet hours 23:00 to 07:30 IST. Digest at 08:00 and 20:00 IST.
- **Cost:** ₹0 beyond your Claude subscription. `cost.allow_paid = false`.
- **Replies and sending:** always you, always manual.
- **Sunday ritual (15 minutes):** read the weekly review page, clear Needs attention, check Tools quotas, adjust one setting if something drifted.

**What you do after this document:** create the 5 accounts in section 4A, create the repo, then open Claude Code in the repo with this document as context and start at build step 1.
