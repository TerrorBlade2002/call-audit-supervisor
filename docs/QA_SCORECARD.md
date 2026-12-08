# QA scorecard, short audit, dashboard and insights

A second, lighter layer on top of the detailed reports. The detailed feedback report and the
detailed checklist are unchanged; this adds a one-screen view of each call and a way to look
across calls.

| Screen | What it answers | Where |
| --- | --- | --- |
| Short audit | How did this call go? Score, HRD failures, 2-line summary, what went well, what to do instead, how each objection was handled | Click a row in the Dashboard, or the **QA** chip on a call |
| QA scorecard (inside the audit) | Why is the score what it is? Every item, its outcome, points, the AI's reason and the evidence | Click the score ring or the HRD chip |
| Dashboard | How is the process / an agent doing? KPI tiles, per-agent breakdown, every audited call, filters, sorting, CSV export | **Dashboard** tab of a portfolio |
| Insights | What should we coach? Items missed most, objections not handled, latest coaching points, and an "ask a question" box | **Insights** tab of a portfolio |
| Transcript | Who said what, and when? Readable in place, downloadable as HTML or text | **☰ Transcript** on an audit, an evidence quote's *Open in transcript*, or the **Transcripts** page |
| Objections | What do customers push back on, and what works? | **Objections** in the header |
| Scorecard builder | What are calls scored against? | **Setup → QA scorecard** |

It is **opt-in per process**: nothing changes for a portfolio until a scorecard is switched on
there.

## How a call is scored

The AI decides one **outcome** per scorecard item. It never produces a number. The score is
computed in code (`backend/app/scorecards/scoring.py`) so it can always be re-derived from the
stored outcomes.

| Outcome | Points | Counted in the score? |
| --- | --- | --- |
| Yes | full | yes |
| Partial (subjective items only) | half | yes |
| No | zero | yes |
| N/A (did not apply on this call) | – | **no** |
| Non-auditable (cannot be judged from a recording) | – | **no** |
| Any outcome on a **monitor-only** item | – | **no** |

`score % = points earned ÷ points that applied × 100`

Consequences, all deliberate:

- **N/A and non-auditable items never lower a score.** They leave both the numerator and the
  denominator. A call that ended early and was handled correctly up to that point scores 100%.
- **Objective items are all-or-nothing.** A "Partial" on an objective item is treated as No.
- **Items marked "cannot be judged from the call"** (CRM notes, dispositions) are never sent to
  the AI and never scored. They show as Non-auditable so a human knows to check them.
- **Monitor-only items** are judged by the AI and shown (in the audit, in Insights, in the
  workbook) but never touch the score, the HRD figure or pass/fail. Use them to watch a new
  requirement before it starts to count.
- **No answer is not a zero.** If the AI returns nothing usable for an item, the item is left
  out rather than silently marked wrong.
- **HRD failure** = an HRD item whose outcome is No. `x / y` = failed ÷ HRD items that applied.
  An HRD failure does **not** force the score to zero (no auto-fail).
- **Pass mark** (default 70%) is set per scorecard. A call at or above it shows green. The mark
  in force when the call was scored is stored with the call, so changing it later does not
  recolour history.
- A call where nothing applied is **"Not scored"**, never 0%.

### Fair, leaning generous

The score feeds agent incentives, so the audit agent's instructions
(`backend/app/judge/quick_audit.py`) say, in short:

- Subjective items: if the agent got most of it right, give **Yes** and note the small gap.
  Partial is for a clear, material shortfall. No is for absent or plainly wrong.
- Doubt is resolved in the agent's favour. A No needs evidence.
- Never mark down something the call did not need or did not reach.
- One mistake, one penalty: the same statement is not marked No under several items.
- Wrong or unverified person: items that only make sense with the right person are N/A, and
  the scorecard's process notes say what may be disclosed. (For collections: the agent must
  *not* name the company, read the Mini-Miranda or mention the debt.)

The agent's prompt is **process-neutral**. Everything specific to a kind of call lives in the
scorecard: the items, each item's AI guidance, and the scorecard's *About this process* notes.
That is what lets a new process (sales, customer service, anything else) be audited from
Setup, with no code change.

### Kept short

Every field of the coaching note has a word budget in the prompt, and a hard cap in code
(`backend/app/scorecards/audit.py`): summary ≤ 2 sentences, ≤ 3 "did well" bullets, ≤ 3
coaching points, each with a line the agent can actually say.

## Building a scorecard

**Setup → QA scorecard → + New scorecard.** Start from a template (collections: Ability /
Cascade, Asset Recovery, Credit Control, Key2 Recovery; general: Customer Service, Sales), a
blank one, or **Import JSON**.

**About this process** is free text the AI reads next to the items: what the calls are, the
terms the team uses, any rule special to this process. For each item:

- wording, and **points**
- severity: **HRD** (high risk) / **MRD** / **LRD**. An item nobody marked is **LRD**; that
  is the default for new items and for imported items with no severity.
- **Objective** (all or nothing) or **Subjective** (partial marks allowed)
- **Can be judged from the call** (untick for CRM / documentation items)
- **Counts in the score** (untick to make the item monitor-only)
- **AI guidance**: what counts as Yes, when it is N/A. This is what the AI reads; edit it to
  change how an item is judged.

Points do not have to total 100. One scorecard per process is **in use** at a time; the first
one created is switched on automatically. Calls are scored against whichever is in use *when
they are processed*.

**Versioning.** A scorecard that has already scored calls is never edited in place. Saving a
change publishes version n+1 and archives the old one; calls already scored keep the score
and the items they were scored with. Deleting (admin only) hides it; scores are kept.

## Call types (how each call is categorised)

Every audited call is put in one of the process's **call types**, or shown as **Not
classified** when none fits (nobody answered, the call dropped before anyone was identified).
Every process starts with three:

| Call type | The AI goes by (editable) |
| --- | --- |
| Right party | The intended customer was reached **and verified as the process requires** (the checks the process notes, knowledge base or scorecard set out, typically two or three). Answering to their name alone is not verification when the process asks for more. |
| Third party | Someone other than the customer answered (family, colleague, receptionist). Also a person who did not complete verification: an unverified person is treated as a third party. |
| Wrong number | The person who answered does not know the customer, or says the customer cannot be reached on this number. |

**Setup → QA scorecard → Call types**: supervisors and admins add, rename, delete or reword
them per process (up to 12). The description is what the AI goes by, so it is where a process
says which verification steps make a right-party call. "Not classified" is reserved.

The classification is a record of what happened, not a mark: the AI is told not to apply the
scorecard's lean-generous rules to it and to count only checks that actually happened. It is
made in the same AI call as the audit, so it costs nothing extra.

Where it shows:

- **Dashboard**: a *Call types* panel under the tiles with the count and share of each type
  for the calls in scope; click one to show only those calls. A *Call type* column and an
  *All call types* filter on the table. The panel ignores its own filter, so it always shows
  the whole split.
- **A call's audit**: the call type and one line on why.
- **Exports**: a *Call type* column in the workbook (after Agent / folder) and in the audit
  summary CSV. Both follow the call-type filter.
- **Ask AI**: the split overall and per agent is in FACTS, and each call block says its type.

Changing the call types later: apply the new version to past calls and the AI is asked to
classify each call again, and nothing else. Scores, item answers and the coaching note are
kept.

## Tracked metrics (recorded on every call, never scored)

A scorecard can carry up to 12 **tracked metrics** next to its scored items (**Setup → QA
scorecard → Tracked metrics**). A metric is an outcome question the AI answers on every call:
*yes*, *no*, or *did not apply*. For every *no* it picks one reason from the metric's own list
and writes one sentence on what happened. Metrics never touch the score, the HRD count or
pass / fail, and the AI is told not to be lenient on them: they record what happened.

Each metric has three fields, all editable:

- **Metric**: its name, for example *Right party reached*.
- **What counts as achieved, and when it does not apply**: the definition the AI follows.
  Chained metrics are written here ("applies only when the right party was reached").
- **Reasons when it was not achieved**: one per line. A fixed list is what makes "why"
  countable across calls. *Other* is always available; a label the AI does not copy exactly
  is counted as *Other*.

The collections templates ship with three: *Right party reached*, *Promise to pay secured*
and *Negotiated for a better payment*. They are a starting point, not a rule.

Where they show:

| Place | What |
| --- | --- |
| **Insights → Tracked metrics** | Rate (of the calls the metric applied to), the reasons it was missed with counts, the latest calls behind each reason (click to open the audit), and the rate per agent with that agent's main reasons |
| **A call's audit** | Each metric's answer, reason, one-line detail and evidence quote. Supervisors and above only: an agent opening their own audit does not get them |
| **Ask AI** | The same figures are in FACTS, and each call block lists its metrics |
| **Scorecard workbook** | A *Tracked metrics* sheet: one row per recording, answer and reason per metric |

They are judged in the same AI call as the scorecard, so they add no AI calls on new uploads.

Read the rates for what they are: the share of the **uploaded recordings** the metric applied
to. If only connected calls are uploaded, the right-party rate here is not the dialer's
right-party rate. What this view adds is the reason behind each miss.

## Changing a scorecard after calls were audited

Nothing is ever uploaded again. After saving a new version, **Apply to past calls** (also
**↻ Apply scorecard to past calls** on the Dashboard, for the calls in the current filter)
first shows what each call needs, then does it when confirmed:

| What changed | What happens | AI cost |
| --- | --- | --- |
| Points, severity, pass mark, scored ↔ monitor-only, items removed or re-ordered | Score recalculated from the stored outcomes, instantly | none |
| An item, tracked metric or call type added, reworded or removed, its guidance or reasons changed, objective ↔ subjective | The call goes back to the AI, which is asked **only about that entry**. Every other answer and the coaching note are kept, so adding a metric cannot move a score | one AI call per call |
| A tracked metric removed | Recalculated, instantly | none |
| The process notes changed | Every answer is in question: the call is judged again in full | one AI call per call |
| Call never audited (processed before a scorecard was on, or reports only) | Same: audited now from what is stored | one AI call per call |
| Needs the AI, but retention already removed the recording and transcript | Left exactly as it is | – |

Scores never change on their own: a past call keeps its score until a supervisor applies the
new version to it. The action is recorded in the Activity log. A re-audit that cannot finish
leaves the call and its previous audit untouched. While a call is being re-audited its
status shows **QA RE-AUDIT**.

## Uploading

With a scorecard switched on, **every upload option that runs the AI also produces the short
audit** (All reports, Feedback + ideal, Checklist only). The new option **Quick QA audit**
produces *only* the short audit and the raw transcript: one AI call instead of two or three,
so it is the cheapest way to score a large volume. "Raw transcript only" is never scored.

Cost: one extra Gemini call per call (audio + transcript + scorecard + knowledge base). It runs
alongside the report agents, not after them, so processing time is about the same as before.

## Dashboard

Columns: recording name, uploaded date-time, agent / folder, QA score, HRD failed, outcome.
Tiles: calls audited, average score, share meeting the pass mark, HRD failure rate (failed HRD
checks ÷ HRD checks that applied, pooled across calls), calls with an HRD failure.

- Date: last 7 / 15 / 30 / 60 days, all time, or a custom range (in the viewer's timezone).
- Filters: agent / folder, result (met the pass mark, below it, has an HRD failure, not
  scored), recording-name search.
- Click a column header to sort. First click gives the useful direction: worst score first,
  most HRD failures first.
- **Export**:
  - *Scorecard workbook (Excel)*: sheet 1 has one row per recording (recording, uploaded
    UTC, agent / folder, call type, duration, score %, result, HRD failed x/y) and, for every scorecard
    item, three columns: outcome, points awarded, severity. Further sheets: By agent, Items
    (how often each item was met), About (period, filters, how to read it). It holds results
    only; the AI's reasons and evidence stay in the dashboard.
  - *Audit summary (CSV)*: one row per call with the summary and coaching points.
  - *Objection log (CSV)*: one row per objection: type, how it was handled, what was
    missing, a rebuttal that works.

The tiles, the table and the export always use the same filters.

## Insights and "Ask about these calls"

The standing panels are plain database aggregates. The question box sends the audits in scope
to the AI and returns its answer. It is given:

1. **FACTS** computed in code over every call in scope:
   - the pass mark, totals, per-agent averages and HRD counts;
   - the trend: the last 7 / 14 / 30 days against the same length of time before, and one
     line per week (a comparison is left out when the date filter would cut it short);
   - each agent's most-missed items and the items missed most overall, each with how far
     the average score would rise if it were met on every call;
   - objections ranked worst-handled first, with who did not handle each and the rebuttal
     recorded for it. Types raised fewer than 3 times are listed apart as single cases.
2. the individual call audits (most recent 300) for examples and wording.

It is instructed to take every number from FACTS and never to count calls itself, and to
answer only from what it was given. Nothing is stored; each question is answered fresh from
the database, so answers always match the dashboard for the same filter.

**A figure the AI is not given is a figure it will get wrong or decline to give.** That is
how each FACTS line above got there: live testing showed the pass rate quoted as the pass
mark, "is quality improving?" declined, a what-if left unsized, an agent left out, and a
rebuttal borrowed from a different objection, each until the figure was computed in code.
When managers start asking a new kind of numeric question, add the figure to `build_facts`
in `backend/app/scorecards/insights.py` rather than asking the prompt to work it out.

Known limits: objection types are free text from the audit agent, so near-duplicates
("disputes debt" / "disputes it") are counted apart; anything not captured by the audit
(talk time, silence, sentiment, amounts collected) cannot be answered; beyond 300 calls in
scope the examples and the objection figures come from the most recent 300, while every
other figure still covers every call.

The Ask box's instructions are editable in **Admin → Agent Studio → Ask AI (insights)**, per
process or globally. The QA audit agent's general judging rules are editable under **QA
audit (scorecard)**, per folder, process or globally. Both keep a fixed output format.

## Transcripts

A transcript opens over the page as a conversation with timestamps and a search box, and
downloads as a standalone HTML page or as text. Once a call has a QA audit the speakers are
named Agent and Customer (the audit agent reports which voice is the agent); before that
they are Speaker A / B. Supervisors and above only; agents see the audit without it.

## Results outlive the recordings

Retention (`backend/app/retention.py`) now deletes a call's **recording and transcript** after
the retention period and **keeps everything derived from them**: the call row, the detailed
report, the QA score, the audit and its feedback. Such a call is marked `media_purged`; the
Recording button disappears and transcript downloads return a clear "removed under the
retention policy" message. Deleting a call outright is still available, as an explicit user
action.

> Before this change, retention deleted the whole call, reports included.

Note: audit evidence quotes are short excerpts of the transcript and are kept with the audit.
With PII redaction on for the portfolio they are redacted text.

## Permissions

| Action | Who |
| --- | --- |
| Open a call's short audit | anyone who can open that call's report (incl. agents) |
| See tracked metrics (on an audit, in Insights) | supervisors and admins; never agents |
| Dashboard, Insights, exports | supervisors and admins |
| Create / edit / switch scorecards | supervisors and admins |
| Delete a scorecard | admins |

## For developers

| Piece | File |
| --- | --- |
| Tables (`scorecards`, `scorecard_items`, `call_audits`, `call_audit_items`, `calls.media_purged_at`) | `backend/migrations/versions/0016_qa_scorecards.py`, `backend/app/models/__init__.py` |
| Tracked metrics | stored as `scorecard_items.kind = 'METRIC'` with `reasons`; the answer's reason in `call_audit_items.reason_category`. Prompt block `METRIC_INSTRUCTIONS` in `quick_audit.py`; `metric_stats` in `queries.py`; `carry_over` in `audit.py` (ask the AI only about new entries); editor `frontend/src/components/qa/MetricsEditor.tsx` |
| Call types | `scorecards.call_types` (JSON list of name + description; NULL = the defaults), the answer in `call_audits.call_type`, its reason in `feedback.call_type_reason`. Defaults `DEFAULT_CALL_TYPES` in `templates.py`; prompt block `CALL_TYPE_INSTRUCTIONS` in `quick_audit.py`; `pin_call_type` / `carry_over` in `audit.py`; `call_type_breakdown` in `queries.py`; editor `frontend/src/components/qa/CallTypesEditor.tsx` |
| Scoring rules (pure, no I/O) | `backend/app/scorecards/scoring.py` |
| Built-in templates | `backend/app/scorecards/templates.py` |
| Builder service + versioning | `backend/app/scorecards/service.py` |
| Audit agent (prompt + schema) | `backend/app/judge/quick_audit.py` |
| Run + store an audit | `backend/app/scorecards/audit.py` |
| Apply a scorecard to past calls (recalculate / re-judge) | `backend/app/scorecards/reapply.py`, job state `PENDING_AUDIT`, `handle_audit` in `backend/app/orchestration/handlers.py` |
| Excel workbook + objection log | `backend/app/scorecards/export.py` |
| Transcript view (JSON / HTML / text) | `backend/app/api/transcripts.py` |
| Agent Studio prompts for the two agents | `backend/app/judge/prompt_store.py` |
| Pipeline wiring (`QUICK_AUDIT` option) | `backend/app/orchestration/handlers.py`, `backend/app/judge/options.py` |
| Dashboard / insights queries | `backend/app/scorecards/queries.py`, `backend/app/scorecards/insights.py` |
| API | `backend/app/api/scorecards.py`, `audits.py`, `insights.py` |
| Screens | `frontend/src/components/{AuditView,Dashboard,InsightsPanel,ScorecardBuilder,ObjectionsPanel,TranscriptsPanel}.tsx`, `frontend/src/components/qa/{TranscriptViewer,ReapplyDialog}.tsx` |
| Tests | `backend/tests/test_scorecards.py` |

Deploying: migration `0016` is additive (new tables, one nullable column) and runs with the
usual `alembic upgrade head` on deploy. No new environment variables. One new Python
dependency (`openpyxl`, for the Excel export), installed by the normal image build. No behaviour changes for
a portfolio until a scorecard is switched on there, except the retention change above, which
applies everywhere.
