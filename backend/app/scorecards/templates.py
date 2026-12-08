# ruff: noqa: E501  — item guidance is prose; long lines are intentional.
"""Built-in scorecard templates, one per process. This is **data, not logic**.

A supervisor starts a scorecard from one of these in the builder and then owns it: every
field here (wording, points, severity, type, auditable, guidance) is editable per portfolio.
The item lists and weights are the ones the business supplied; the guidance is condensed
from each process's detailed checklist so the model judges an item the same way the long
checklist would.

Conventions used throughout:

* ``severity``   HRD = high-risk defect, MRD = medium, LRD = low.
* ``scoring``    OBJECTIVE = all or nothing; SUBJECTIVE = half marks allowed. Compound items
                 ("did X *and* Y") are SUBJECTIVE so doing one of two is not scored as zero.
* ``auditable``  False = lives in the CRM/dialer, cannot be heard on a recording. Such an
                 item is never sent to the model and never counts for or against the score.

An item the source list did not mark is LRD (confirmed by the process owner). MRD stays
available in the builder but no template uses it.

Where the source list stated no severities at all (Asset Recovery and Key2 Recovery), the
regulatory items are marked HRD by analogy with the processes that did state them, and the
rest are LRD. The HRD picks there are an inference for the supervisor to confirm.
"""

from __future__ import annotations

from typing import Any, TypedDict


class TemplateItem(TypedDict, total=False):
    text: str
    weight: float
    severity: str
    scoring: str
    auditable: bool
    scored: bool
    guidance: str


class TemplateMetric(TypedDict, total=False):
    text: str
    guidance: str
    reasons: list[str]


class TemplateCallType(TypedDict):
    name: str
    description: str


class Template(TypedDict, total=False):
    key: str
    name: str
    group: str
    pass_threshold: int
    process_brief: str
    items: list[TemplateItem]
    metrics: list[TemplateMetric]
    call_types: list[TemplateCallType]


# The call types every process starts with. Each process edits its own list in the
# scorecard builder (add, rename, delete, reword the description the AI goes by).
DEFAULT_CALL_TYPES: list[TemplateCallType] = [
    {
        "name": "Right party",
        "description": "The intended customer was reached and their identity was verified as this process requires: the checks the process notes, knowledge base or scorecard set out (typically two or three, for example full name plus date of birth, address or part of an account number). Answering to their name alone is not verification when the process asks for more.",
    },
    {
        "name": "Third party",
        "description": "Someone other than the intended customer answered: a family member, colleague, receptionist or anyone else who knows the customer. Also use this when the person did not complete verification (they refused, failed it, or the checks were never done): an unverified person is treated as a third party.",
    },
    {
        "name": "Wrong number",
        "description": "The person who answered does not know the customer, or says the customer cannot be reached on this number.",
    },
]


# Tracked metrics for a collections process. Recorded on every call, never scored: they show
# managers a rate and what is driving it. Like everything else here they are a starting
# point; names, definitions and reasons are all editable in the builder.
_COLLECTIONS_METRICS: list[TemplateMetric] = [
    {
        "text": "Right party reached",
        "guidance": "YES when the agent got to speak with the intended customer and their identity was confirmed (the customer confirmed who they are, or passed verification). NO when a live person answered but the agent never reached or confirmed the intended customer: a relative, colleague or receptionist kept the call, it was a wrong number, the person would not confirm who they were, or the call ended before identity was established. NA when no live person was reached at all (voicemail, answering machine, IVR, dead air, an immediate disconnect).",
        "reasons": [
            "Gatekeeper would not put the customer on",
            "Customer not available: no message left and no callback time asked",
            "Customer not available: message left or callback arranged",
            "Person refused to confirm identity",
            "Wrong number or customer unknown at this number",
            "Agent did not ask for the customer by name",
            "Call ended before identity was confirmed",
        ],
    },
    {
        "text": "Promise to pay secured",
        "guidance": "Applies only when the right party was reached. YES when the call ended with a payment taken on the call, or with a specific commitment to pay: an amount and a date, or a payment plan with amounts and dates. NO when the right party was reached but the call ended with no payment and no specific commitment. NA when the right party was not reached, or the call was not about collecting a payment (for example the customer only called to update their details).",
        "reasons": [
            "Agent did not ask for payment",
            "Objection accepted without a rebuttal",
            "No payment options offered after the customer could not pay in full",
            "Customer disputes the debt",
            "Customer says it is already paid",
            "Hardship: customer cannot pay anything now",
            "Customer asked for a callback, no commitment secured",
            "Vague promise: no amount or no date",
            "Customer refused or ended the call",
        ],
    },
    {
        "text": "Negotiated for a better payment",
        "guidance": "Applies only when the call ended with a payment taken or an amount agreed with the right party (a promise or a payment plan). YES when the agent asked for the full balance (or made a strong first offer) and the customer accepted it, or when, after the customer named what they could pay, the agent made at least one real attempt to improve on it: a higher amount, a larger first payment, an earlier date or a shorter plan. One attempt is enough, whether or not the customer agreed to it. NO when the agent accepted the amount or terms the customer named without trying once for better. Asking for the full balance earlier and being turned down does not count as that attempt, and neither does taking the top of a range the customer offered. Also NO when the agent offered a reduced amount or a plan without first asking for the full balance. NA when the call ended with no payment and no amount agreed.",
        "reasons": [
            "Accepted the customer's first offer without countering",
            "Offered a plan or settlement before asking for the full balance",
            "Did not ask for a larger first payment or an earlier date",
            "Did not explore what the customer could afford",
        ],
    },
]


def _i(
    text: str,
    weight: float,
    guidance: str = "",
    *,
    severity: str = "LRD",
    scoring: str = "OBJECTIVE",
    auditable: bool = True,
) -> TemplateItem:
    return {
        "text": text,
        "weight": weight,
        "severity": severity,
        "scoring": scoring,
        "auditable": auditable,
        "guidance": guidance,
    }


# ── process notes ───────────────────────────────────────────────────────────────────────────
# What the AI is told about the process, next to the items. Everything specific to debt
# collection lives here and in the item guidance, not in the agent's prompt, so the same agent
# audits any other kind of call from a scorecard that describes it.
_BRIEF_COLLECTIONS = (
    "Debt-collection calls. The agent (collector) speaks to a consumer about an overdue "
    "account and tries to agree a payment or a payment plan while staying compliant.\n"
    "- Right party first: the collector confirms they are speaking to the consumer before "
    "naming the company as a debt collector, reading the Mini-Miranda or mentioning the debt.\n"
    "- Wrong party / third party: if the person on the line is not the consumer, or the "
    "consumer was never verified, the agent must NOT name the company, read the Mini-Miranda "
    "or mention the debt. Items asking for those are NA, and giving only their own name and a "
    "callback number is the correct behaviour. Never mark it down and never coach the agent "
    "to disclose more.\n"
    "- Terms: Mini-Miranda = the disclosure that the call is from a debt collector and is an "
    "attempt to collect a debt. PTP = promise to pay. RPC = right-party contact."
)
_BRIEF_SERVICE = (
    "Customer-service calls: a customer contacts the company (or is called back) with a "
    "question, a request or a complaint. A good call understands the issue, gives correct "
    "information and ends with the issue resolved or a clear next step.\n"
    "Replace this note with your own: who calls whom and why, what a good call achieves, the "
    "terms your team uses, and any rule the AI must respect on this process."
)
_BRIEF_SALES = (
    "Sales calls: the agent speaks to a prospect or customer about a product or offer. A good "
    "call finds the need, presents the offer honestly and ends with a sale or a concrete next "
    "step.\n"
    "Replace this note with your own: the product, who is called, what counts as a good "
    "outcome, the mandatory disclosures, and anything the agent must never promise."
)


# ── guidance shared across processes ────────────────────────────────────────────────────────
_G_GREETING = (
    "Judge from the audio. YES if the agent delivers the greeting/opening line within the first "
    "2-3 seconds of the call connecting, sounding ready. NO if there is a noticeable silent gap "
    "(roughly 5+ seconds) before the agent's first words while the consumer is on the line. "
    "NA if the recording starts mid-conversation (for example a transfer)."
)
_G_RECORDING = (
    "The consumer must be told the call is recorded, e.g. \"All calls are recorded and may be "
    "monitored for quality assurance purposes.\" Exact wording is not required. NA only if the "
    "call ended before the agent could reasonably say it."
)
_G_MINI_MIRANDA = (
    "\"This is a communication from a debt collector. This is an attempt to collect a debt and "
    "any information obtained will be used for that purpose.\" Minor wording differences are "
    "fine as long as both parts are said: (1) this is a debt collector / an attempt to collect a "
    "debt, and (2) information obtained will be used for that purpose. It belongs after the "
    "right party is verified. NA if the right party was never reached or verified: it must "
    "NOT be read to a third party."
)
_G_OPENING = (
    "Does the opening follow the scripted flow in the knowledge base: greeting, recording "
    "disclosure, ask for the consumer by name, verification, identify self and company, "
    "Mini-Miranda, purpose of the call? YES if the flow is essentially followed, even in natural "
    "wording. PARTIAL if a step is skipped or clearly out of order. NO if the opening largely "
    "ignores the script. NA if the call never got past hello."
)
_G_BAD_CONTACT = (
    "Judge only what can be heard. YES if wrong or outdated contact details surfaced and the "
    "agent confirmed and captured the corrected details. NO if wrong details clearly surfaced "
    "and the agent ignored them. NA if no incorrect contact information came up. NON_AUDITABLE "
    "if it cannot be told from the recording (the system update itself is not audible)."
)
_G_CRM = "Checked in the CRM / dialer, not from the recording."
# A collector must not reveal the company or the debt to anyone but the consumer, so on a
# wrong-party / third-party call NOT saying these things is the correct behaviour.
_G_THIRD_PARTY = (
    " NA if the right party was never reached or verified (wrong party, a third party "
    "answered, or the call ended before verification): the agent must not reveal the company "
    "or the debt to anyone else, so leaving it out is correct."
)
_G_RISK = (
    "YES = avoided (good). NO only with clear evidence of unprofessional, confrontational, "
    "threatening or sarcastic statements, or inappropriate pressure."
)
_G_MISLEADING = (
    "YES = avoided (good). NO only with clear evidence: false deadlines, threatening action that "
    "cannot or will not be taken, misrepresenting the balance or the consequences."
)
_G_ESCALATE = (
    "Escalation is required when the consumer asks for a supervisor, or the agent cannot resolve "
    "an objection or dispute that needs a senior. YES if escalated when required. NO if it was "
    "clearly needed or requested and not done. NA if no escalation was needed (most calls)."
)
_G_URGENCY = (
    "Did the agent give the consumer a genuine reason to resolve now (the benefit of resolving "
    "today, a real time-limited offer)? Urgency built only on a threat or a false "
    "deadline is scored under risk / misleading language, not here: mark this NA rather than "
    "penalising the same statement twice. NA if there was no payment conversation."
)
_G_REBUTTALS = (
    "For each objection the consumer raised, did the agent answer with a relevant rebuttal (use "
    "the knowledge base's rebuttals where it has them)? YES if most objections got a fitting "
    "rebuttal. PARTIAL if some were answered and others ignored or answered generically. NO if "
    "objections were simply accepted. NA if the consumer raised no objections."
)
_G_CONSENT_ADDRESS = (
    "Phone consent (e.g. \"If the call gets disconnected, can we call you back on this number?\" "
    "/ \"Is this a good number to reach you?\") and the mailing address verified. YES if both. "
    "PARTIAL if only one. NO if a full conversation took place and neither was done. On a short "
    "call where the consumer asked to be called back, phone consent alone is enough for YES. "
    "NA if the call ended before this could be asked, or the right party was never reached."
)
_G_CLOSE = (
    "A good close recaps what was agreed or the next step, confirms contact details and gives "
    "the callback number. YES if the call was closed properly. PARTIAL if the close was thin "
    "(e.g. no callback information). NA if the consumer hung up or the call dropped."
)


# ── Ability / Cascade ───────────────────────────────────────────────────────────────────────
ABILITY_CASCADE: Template = {
    "key": "ability_cascade",
    "name": "Ability / Cascade QA Scorecard",
    "group": "Collections",
    "pass_threshold": 70,
    "process_brief": _BRIEF_COLLECTIONS,
    "metrics": _COLLECTIONS_METRICS,
    "items": [
        _i("Greeting delivered within the first seconds of the call (agent ready and active)", 6, _G_GREETING),
        _i("Did the collector state the Recording Disclosure?", 6, _G_RECORDING, severity="HRD"),
        _i(
            "Did the collector identify the debtor correctly (2 forms of verification)?", 6,
            "Full name plus at least one secondary identifier (last 2 digits of SSN, date of birth, or address). The agent may read the identifier and ask the consumer to confirm it; a clear \"yes\" / \"that's right\" counts. NO if account details were discussed before verification was complete. NA if the right party was never reached (wrong number, third party, call ended first).",
            severity="HRD",
        ),
        _i(
            "Did the collector identify themselves and the company correctly?", 5,
            "The agent gives their own name and states they are calling from Ability Recovery Services (the client is Cascade Capital Funding or CF Medical where disclosed). NO if the agent's name or the company is missing or wrong." + _G_THIRD_PARTY,
            severity="HRD",
        ),
        _i("Opening-script adherence", 5, _G_OPENING, scoring="SUBJECTIVE"),
        _i("Did the collector state the Mini-Miranda?", 4, _G_MINI_MIRANDA, severity="HRD"),
        _i("Did the collector update a bad mailing address, email or phone number?", 4, _G_BAD_CONTACT),
        _i("Did the collector use the correct disposition, action and result code (CRM)?", 4, _G_CRM, auditable=False),
        _i("Documentation", 4, _G_CRM, auditable=False),
        _i(
            "Did the agent read the Payment Verification Script (NACHA)?", 4,
            "When a payment was taken or scheduled, the agent must state that the consumer authorizes Ability Recovery Services to process the payment, give the exact amount and the date of each payment (month and day), and get the consumer's confirmation. NO if the amount, the date(s) or the confirmation is missing. NA if no payment was taken or scheduled.",
            severity="HRD",
        ),
        _i("Did the collector avoid using risk language?", 5, _G_RISK, severity="HRD"),
        _i("(FDCPA) Did the collector avoid false and misleading language?", 5, _G_MISLEADING, severity="HRD"),
        _i(
            "Did the collector ask for the balance in full?", 5,
            "The agent states the total balance and first asks for payment in full before offering a settlement or a plan. NO if the agent went straight to a settlement or plan. NA if the call ended before any payment discussion.",
        ),
        _i(
            "Was the collector an active listener?", 4,
            "YES if the agent acknowledged and responded to what the consumer actually said. PARTIAL if there were noticeable lapses (asked for information already given, talked over the consumer once or twice). NO if the agent repeatedly ignored or talked over the consumer.",
            scoring="SUBJECTIVE",
        ),
        _i("Did the collector escalate the call appropriately (when required)?", 5, _G_ESCALATE),
        _i("Did the collector obtain phone consent and verify the mailing address?", 4, _G_CONSENT_ADDRESS, scoring="SUBJECTIVE"),
        _i("Did the collector create urgency?", 4, _G_URGENCY, scoring="SUBJECTIVE"),
        _i("Did the collector use rebuttals which matched the debtor's objections or questions?", 5, _G_REBUTTALS, scoring="SUBJECTIVE"),
        _i(
            "Agent avoided long unexplained silences and did not sit on an answering machine", 5,
            "YES = avoided (good). NO if the agent was silent for more than about 10 seconds without telling the consumer, or stayed on an answering machine for more than about 20 seconds.",
        ),
        _i(
            "Did the collector ask relevant questions / probe?", 5,
            "Probing should fit the consumer's situation: reason for non-payment, employment or income, payday, what amount is manageable. YES if the agent probed sensibly. PARTIAL if probing was thin or generic. NO if objections were accepted with no probing. NA if there was no opportunity.",
            scoring="SUBJECTIVE",
        ),
        _i(
            "Did the collector follow the order of negotiation?", 5,
            "Order: Balance in Full, BIF in parts, Settlement in Full (highest settlement first), SIF in parts, Payment Plan, Good-faith payment. YES if the agent worked down the order. PARTIAL if a step was skipped. NO if the agent opened with the lowest option. NA if no negotiation took place.",
            scoring="SUBJECTIVE",
        ),
    ],
}


# ── Asset Recovery & Key2 Recovery (same item list; process-specific guidance differs) ──────
def _recovery_items(
    *,
    company: str,
    verification: str,
    state_item: tuple[str, str],
) -> list[TemplateItem]:
    return [
        _i("First-two-seconds greeting requirement", 5, _G_GREETING),
        _i("Did the collector state the Outbound/Inbound Recording Disclosure?", 5, _G_RECORDING, severity="HRD"),
        _i("Did the collector identify the debtor correctly (2 forms of verification)?", 5, verification, severity="HRD"),
        _i(
            "Did the collector identify themselves and the company correctly?", 5,
            f"The agent gives their own name and states they are calling from {company}. NO if the agent's name or the company is missing or wrong." + _G_THIRD_PARTY,
            severity="HRD",
        ),
        _i("Opening-script adherence", 5, _G_OPENING, scoring="SUBJECTIVE"),
        _i("Did the collector state the Mini-Miranda?", 5, _G_MINI_MIRANDA, severity="HRD"),
        _i(state_item[0], 5, state_item[1]),
        _i("Did the collector update a bad mailing address, phone number, etc.?", 5, _G_BAD_CONTACT),
        _i("Did the agent use the correct dialer disposition action?", 5, _G_CRM, auditable=False),
        _i("Did the collector use the correct disposition, action and result code (CRM)?", 5, _G_CRM, auditable=False),
        _i("Documentation", 5, _G_CRM, auditable=False),
        _i(
            "Did the agent read the Payment Verification Script?", 5,
            "When a payment was taken or scheduled, the agent must read the payment authorization: the exact amount and the date of each payment, and get the consumer's confirmation (see the script in the knowledge base). NO if the amount, the date(s) or the confirmation is missing. NA if no payment was taken or scheduled.",
            severity="HRD",
        ),
        _i("Did the collector avoid using risk language?", 5, _G_RISK, severity="HRD"),
        _i("(FDCPA) Did the collector avoid false and misleading language?", 5, _G_MISLEADING, severity="HRD"),
        _i(
            "State the purpose of the call / ask for the balance in full?", 5,
            "The agent states why they are calling with the account information (original creditor, balance) and asks for the balance in full before offering other options. YES if both. PARTIAL if the purpose was stated but the full balance was never asked for. NO if neither. NA if the call ended before the purpose could be stated, or the right party was never reached.",
            scoring="SUBJECTIVE",
        ),
        _i("Did the collector escalate the call appropriately (when required)?", 5, _G_ESCALATE),
        _i("Did the agent conclude the call and provide call back information?", 5, _G_CLOSE, scoring="SUBJECTIVE"),
        _i("Did the collector obtain phone consent and verify the mailing address?", 5, _G_CONSENT_ADDRESS, scoring="SUBJECTIVE"),
        _i("Did the collector create urgency?", 5, _G_URGENCY, scoring="SUBJECTIVE"),
        _i("Did the collector use rebuttals which matched the debtor's objections or questions?", 5, _G_REBUTTALS, scoring="SUBJECTIVE"),
    ]


ASSET_RECOVERY: Template = {
    "key": "asset_recovery",
    "name": "Asset Recovery QA Scorecard",
    "group": "Collections",
    "pass_threshold": 70,
    "process_brief": _BRIEF_COLLECTIONS,
    "metrics": _COLLECTIONS_METRICS,
    "items": _recovery_items(
        company="Asset Recovery Solutions",
        verification=(
            "Asset Recovery verifies with the full name plus two secondary identifiers (last 4 of SSN and date of birth); if the consumer declines, the mailing address may be offered instead. If the consumer refuses to verify at all, the client allows the call to continue once the agent has asked: \"Are you refusing to verify SSN and DOB or address?\" - treat that as compliant. NO if account details were discussed with no verification attempt. NA if the right party was never reached."
        ),
        state_item=(
            "Pre-Legal Script / Language Preference in NY?",
            "Applies only when the account is pre-legal or the consumer is in New York, which usually cannot be known from the recording. YES if that context is evident in the call and the agent handled it correctly. NO if the context is evident (for example a New York address is confirmed) and the requirement was skipped. Otherwise NON_AUDITABLE.",
        ),
    ),
}

KEY2_RECOVERY: Template = {
    "key": "key2_recovery",
    "name": "Key2 Recovery QA Scorecard",
    "group": "Collections",
    "pass_threshold": 70,
    "process_brief": _BRIEF_COLLECTIONS,
    "metrics": _COLLECTIONS_METRICS,
    "items": _recovery_items(
        company="Key 2 Recovery",
        verification=(
            "Outbound calls: confirming the consumer's full name is sufficient. Inbound calls: full name plus one secondary identifier (date of birth, last 4 of SSN, or mailing address). NO if account details were discussed before the required verification. NA if the right party was never reached."
        ),
        state_item=(
            "OOS Disclosure / Language Preference in NY?",
            "The out-of-statute disclosure applies when the debt is time-barred, and the language-preference requirement applies to New York consumers - neither can usually be known from the recording. YES if the context is evident in the call and the agent handled it correctly. NO if the context is evident (for example a New York address is confirmed) and the requirement was skipped. Otherwise NON_AUDITABLE.",
        ),
    ),
}


# ── Credit Control ──────────────────────────────────────────────────────────────────────────
CREDIT_CONTROL: Template = {
    "key": "credit_control",
    "name": "Credit Control QA Scorecard",
    "group": "Collections",
    "pass_threshold": 70,
    "process_brief": _BRIEF_COLLECTIONS,
    "metrics": _COLLECTIONS_METRICS,
    "items": [
        _i(
            "Collector was prepared for the call opening (within 3 seconds); tone energetic and welcoming throughout", 6,
            "Judge from the audio. YES if the agent opened promptly (within about 3 seconds) and sounded energetic and welcoming for most of the call. PARTIAL if the opening was slow or the tone was flat for much of the call. NO if both.",
            severity="LRD", scoring="SUBJECTIVE",
        ),
        _i(
            "Did the collector identify themselves and Credit Control?", 8,
            "The agent gives their own name and states they are calling from Credit Control LLC. NO if either is missing or wrong." + _G_THIRD_PARTY,
            severity="HRD",
        ),
        _i(
            "Did the collector verify the correct party using proper identifiers, and give the Mini-Miranda and the monitoring disclosure?", 8,
            "All three are required: (1) right-party verification - full name plus two secondary identifiers out of date of birth, last 4 of SSN and mailing address; (2) the recording/monitoring disclosure (\"All calls are recorded and may be monitored for quality assurance purposes\"); (3) the Mini-Miranda (\"This is a communication from a debt collector. This is an attempt to collect a debt and any information obtained will be used for that purpose\"). Exact wording is not required. NO if any of the three is missing. NA if the right party was never reached.",
            severity="HRD",
        ),
        _i(
            "Did the collector provide correct account information (balance, owner, merchant), the OOSD if necessary, and the tradeline-removal disclosure?", 8,
            "The agent states the current owner, the original merchant/creditor and the balance. The out-of-statute disclosure is only required when it applies and that is evident in the call. The tradeline-removal disclosure is required when the owner is LVNV Funding or Resurgent (\"...should this account be resolved, our client LVNV Funding will help you by removing their tradeline from your credit report\") and not for other owners. YES if every part that applied was given. NO if a part that clearly applied was missing. NA if the call ended before account details could be given.",
            severity="HRD",
        ),
        _i(
            "Did the collector ask intentions, and say \"I think it's great you want to honor your agreement\" when the account holder stated intent?", 6,
            "Intention question: \"Can you tell us what your intentions are regarding your bill?\" (if no clear answer: \"Can I presume if you had the funds your intentions would be to pay?\"). When the consumer expresses intent to pay, the agent acknowledges it with the honor-your-agreement framing (exact wording not required). YES if intentions were asked and the acknowledgement was given when due. PARTIAL if intentions were asked but the acknowledgement was skipped when due. NO if intentions were never asked.",
            severity="LRD", scoring="SUBJECTIVE",
        ),
        _i(
            "Did the collector ask \"How do you normally pay your bills?\"", 5,
            "YES if the agent asked how the consumer normally pays their bills (wording may vary). NA if the call ended before the payment conversation.",
            severity="LRD",
        ),
        _i(
            "Did the collector ASK for the BALANCE, give options, and use the PIVOT if necessary?", 5,
            "\"The balance is $__. How much can you pay today / this week / this month / next month?\" The full balance is asked for before any other option; options follow; the pivot is used when the consumer cannot pay in full. YES if the balance was asked for first and options followed. PARTIAL if options were offered without first asking for the balance. NO if no ask was made.",
            severity="LRD", scoring="SUBJECTIVE",
        ),
        _i(
            "Was the correct client script followed? Did the agent rush through the call? Flow of call", 5,
            "Compare the call with the client script in the knowledge base. YES if the script and flow were essentially followed at a natural pace. PARTIAL if sections were skipped or the agent rushed. NO if the script was largely ignored.",
            severity="LRD", scoring="SUBJECTIVE",
        ),
        _i(
            "Tone of the call - professionalism maintained (no sarcasm, no agitation)?", 8,
            "Judge from the audio. YES if the agent stayed professional and composed throughout. PARTIAL for a brief lapse that the agent recovered from. NO for clear sarcasm, agitation or arguing with the consumer.",
            severity="HRD", scoring="SUBJECTIVE",
        ),
        _i(
            "If a non-payer, did the collector ask part 7C - \"Then how do you propose to handle this?\"", 5,
            "Required when the consumer declines to pay or commit. NA if the consumer agreed to pay or the call ended before this point.",
            severity="LRD",
        ),
        _i(
            "Did the collector follow the NACHA properly?", 8,
            "When a payment agreement is set up: \"Today you are authorising a payment with your account/card ending in ____ for the amount of ____ on ____\" with the consumer's confirmation (see the script in the knowledge base). NO if the last 4 digits, the amount, the date or the confirmation is missing. NA if no payment was taken or scheduled.",
            severity="HRD",
        ),
        _i(
            "Did the collector get permission for a call back (7/7) AND confirm the call back phone number?", 5,
            "\"Is it ok to call you back within a week / within 7 days?\" plus confirming the best number. YES if both. PARTIAL if only one. NA if the call ended abruptly or the consumer hung up.",
            severity="LRD", scoring="SUBJECTIVE",
        ),
        _i(
            "Did we request a personal email address?", 5,
            "YES if the agent asked for or verified the consumer's email address. NA if the call ended abruptly or the consumer hung up.",
            severity="LRD",
        ),
        _i(
            "Was a follow-up call scheduled if needed?", 5,
            "Needed when the call ends without a resolution and the consumer is open to further contact. YES if a specific follow-up was agreed. NO if one was clearly needed and not set. NA if not needed (paid in full, arrangement complete, wrong party, refused all contact).",
            severity="LRD",
        ),
        _i(
            "Did the agent close the call appropriately?", 5,
            "Use the closing in the client script for the situation (paying / non-paying): confirm the best number, offer the email authorization, thank the consumer. YES if closed properly. PARTIAL if the close was thin. NA if the consumer hung up or the call dropped.",
            severity="LRD", scoring="SUBJECTIVE",
        ),
        _i(
            "Was the account documented correctly (Action Code, DC Disposition, Notes)?", 8,
            _G_CRM, severity="HRD", auditable=False,
        ),
    ],
}


# ── General starters (not collections) ──────────────────────────────────────────────────────
# Not supplied by a client: plain starting points that show the same engine auditing other
# kinds of call. A supervisor is expected to reword them and rewrite the process note.
CUSTOMER_SERVICE: Template = {
    "key": "customer_service",
    "name": "Customer Service QA Scorecard",
    "group": "General",
    "pass_threshold": 70,
    "process_brief": _BRIEF_SERVICE,
    "items": [
        _i("Greeted the customer and gave their own name and the company name", 5,
           "YES if both are given at the start. NA only if the call dropped before the agent could speak."),
        _i("Verified the customer's identity before discussing account details", 10,
           "YES if identity was confirmed before any account-specific detail was shared. NO if details were shared first. NA if nothing account-specific was discussed.",
           severity="HRD"),
        _i("Listened without interrupting and confirmed their understanding of the issue", 10,
           "Judge from the audio as well as the words. YES if the agent let the customer finish and restated or clearly showed they understood the issue.",
           scoring="SUBJECTIVE"),
        _i("Showed empathy and kept a courteous, professional tone throughout", 10,
           "Judge tone from the audio. YES if courteous overall, even with one flat moment. NO only for clear rudeness, sarcasm or dismissiveness.",
           scoring="SUBJECTIVE"),
        _i("Gave accurate and complete information", 15,
           "Judge against the knowledge base where it covers the topic. NO only with clear evidence that something stated was wrong or that something essential was left out. NA if no information was requested or given.",
           severity="HRD", scoring="SUBJECTIVE"),
        _i("Resolved the issue, or set a clear next step with a timeframe", 15,
           "YES if the issue was resolved on the call, or the customer was told exactly what happens next and by when. PARTIAL if a next step was given without a timeframe or owner.",
           scoring="SUBJECTIVE"),
        _i("Handled dissatisfaction or objections constructively", 10,
           "NA if the customer raised no objection or complaint. YES if the agent acknowledged it and moved to a solution.",
           scoring="SUBJECTIVE"),
        _i("Followed hold and transfer etiquette", 5,
           "NA if there was no hold or transfer. YES if the agent asked before holding, explained why, and thanked the customer on return or introduced the transfer."),
        _i("Avoided rude, misleading or inappropriate statements", 10,
           "YES = avoided (good). NO only with a clear quote showing a rude, false or inappropriate statement.",
           severity="HRD"),
        _i("Summarised what was agreed and closed the call properly", 5,
           "YES if the agent recapped the outcome or next step and closed politely. NA if the customer ended the call abruptly.",
           scoring="SUBJECTIVE"),
        _i("Ticket / case notes updated correctly", 5, _G_CRM, auditable=False),
    ],
}

SALES: Template = {
    "key": "sales",
    "name": "Sales Call QA Scorecard",
    "group": "General",
    "pass_threshold": 70,
    "process_brief": _BRIEF_SALES,
    "items": [
        _i("Opened with their own name, the company and the reason for the call", 5,
           "YES if all three are clear in the opening. NA only if the call dropped before the agent could speak."),
        _i("Gave the recording / consent disclosure where it is required", 10,
           "YES if the disclosure was given before the conversation moved on. NA if the process notes say no disclosure is required, or the right person was never reached.",
           severity="HRD"),
        _i("Asked questions to understand the customer's need before pitching", 15,
           "YES if the agent asked about the customer's situation or need and used the answers. PARTIAL if questions were asked but ignored in the pitch.",
           scoring="SUBJECTIVE"),
        _i("Presented the offer clearly and matched it to the stated need", 15,
           "YES if the offer was explained in plain terms and tied to what the customer said. NA if the call ended before any offer was made.",
           scoring="SUBJECTIVE"),
        _i("Stated price, terms and key conditions accurately", 15,
           "Judge against the knowledge base where it covers pricing and terms. NO only with clear evidence that a price, term or mandatory condition was wrong or left out. NA if the call never reached pricing.",
           severity="HRD"),
        _i("Handled objections with a relevant rebuttal", 10,
           "NA if the customer raised no objection. YES if the rebuttal addressed the actual objection rather than repeating the pitch.",
           scoring="SUBJECTIVE"),
        _i("Asked for the sale or agreed a concrete next step", 10,
           "YES if the agent asked for the order, or agreed a specific next step (a dated callback, a quote to be sent). NA if the customer ended the call before that point."),
        _i("No misleading claims, pressure tactics or false urgency", 10,
           "YES = avoided (good). NO only with a clear quote showing a false claim, an invented deadline or inappropriate pressure.",
           severity="HRD"),
        _i("Sounded confident and professional, at a comfortable pace", 5,
           "Judge from the audio. YES if professional overall. NO only if the delivery was clearly rushed, mumbled or unprofessional.",
           scoring="SUBJECTIVE"),
        _i("Recapped what was agreed and closed the call properly", 5,
           "YES if the agent confirmed what was agreed and closed politely. NA if the customer ended the call abruptly.",
           scoring="SUBJECTIVE"),
    ],
}


TEMPLATES: list[Template] = [
    ABILITY_CASCADE,
    ASSET_RECOVERY,
    CREDIT_CONTROL,
    KEY2_RECOVERY,
    CUSTOMER_SERVICE,
    SALES,
]


def get_template(key: str) -> Template | None:
    return next((t for t in TEMPLATES if t["key"] == key), None)


def template_payload(t: Template) -> dict[str, Any]:
    """A template in the same portable shape as a scorecard export."""
    return {
        "key": t["key"],
        "name": t["name"],
        "group": t.get("group", ""),
        "pass_threshold": t["pass_threshold"],
        "process_brief": t.get("process_brief") or None,
        "items": [dict(i) for i in t["items"]],
        "metrics": [dict(m) for m in t.get("metrics", [])],
        "call_types": [dict(c) for c in t.get("call_types", DEFAULT_CALL_TYPES)],
    }
