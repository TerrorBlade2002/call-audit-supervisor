"""Deterministic scorecard scoring. Pure logic, no I/O, no model.

The model only ever says *what happened* on each item (YES / NO / PARTIAL / NA /
NON_AUDITABLE). Every number a supervisor sees — points, the unified score, the HRD failure
count — is computed here, from those outcomes and the scorecard's weights. That split is
deliberate: the score is tied to agent incentives, so it has to be reproducible and explainable
from the item outcomes alone, not something a language model was asked to add up.

The rules, all of them:

* YES      -> full marks.
* NO       -> zero.
* PARTIAL  -> half marks, and only on a SUBJECTIVE item. On an OBJECTIVE item (all-or-nothing by
              definition) a PARTIAL is treated as NO: the requirement was not fully met.
* NA / NON_AUDITABLE -> the item is left out of the score entirely, numerator AND denominator.
              A call is never marked down for something that did not apply or could not be
              judged from a recording, so a call that ended early can still score 100%.
* An item the scorecard flags as not auditable is NON_AUDITABLE whatever the model says.
* An item the model returned nothing for is NON_AUDITABLE, never a silent zero.
* A *monitor-only* item (``scored=False``) keeps the outcome the model gave it, so a
  supervisor can watch it, but it adds nothing to either side of the score and is not
  an HRD check. Flipping an item between scored and monitor-only is pure arithmetic:
  the stored outcome is reused, the model is not asked again.

``score_pct`` is ``None`` (not 0) when nothing at all could be scored.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Literal

Outcome = Literal["YES", "NO", "PARTIAL", "NA", "NON_AUDITABLE"]

OUTCOMES: tuple[str, ...] = ("YES", "NO", "PARTIAL", "NA", "NON_AUDITABLE")
SEVERITIES: tuple[str, ...] = ("HRD", "MRD", "LRD")
SCORING_TYPES: tuple[str, ...] = ("OBJECTIVE", "SUBJECTIVE")

#: Share of an item's points a PARTIAL earns.
PARTIAL_CREDIT = 0.5

_SCORED = {"YES", "NO", "PARTIAL"}


@dataclass(frozen=True)
class ItemSpec:
    """The scoring-relevant definition of one scorecard item."""

    id: uuid.UUID
    weight: float
    severity: str = "LRD"
    scoring: str = "OBJECTIVE"
    auditable: bool = True
    scored: bool = True  # False = monitor only


@dataclass(frozen=True)
class ItemScore:
    item_id: uuid.UUID
    outcome: Outcome
    awarded: float
    possible: float  # 0 when the item is excluded (NA / NON_AUDITABLE / monitor-only)


@dataclass(frozen=True)
class ScoreSummary:
    items: list[ItemScore]
    points_awarded: float
    points_possible: float
    score_pct: float | None  # None = nothing was scorable
    hrd_total: int  # HRD items that were actually scored
    hrd_failed: int  # ...of which the outcome was NO


def normalize_outcome(spec: ItemSpec, raw: str | None) -> Outcome:
    """Map the model's raw outcome for an item onto the outcome that is actually scored."""
    if not spec.auditable:
        return "NON_AUDITABLE"
    value = (raw or "").strip().upper().replace("-", "_").replace(" ", "_")
    if value not in OUTCOMES:
        return "NON_AUDITABLE"  # no usable judgement -> exclude, never a silent zero
    if value == "PARTIAL" and spec.scoring.upper() != "SUBJECTIVE":
        return "NO"
    return value  # type: ignore[return-value]


def score_item(spec: ItemSpec, raw: str | None) -> ItemScore:
    outcome = normalize_outcome(spec, raw)
    weight = max(float(spec.weight), 0.0)
    if outcome not in _SCORED or not spec.scored:
        # Did not apply, could not be judged, or is monitor-only: the outcome is kept
        # for display, and the item stays out of the numerator and the denominator.
        return ItemScore(spec.id, outcome, 0.0, 0.0)
    if outcome == "YES":
        awarded = weight
    elif outcome == "PARTIAL":
        awarded = round(weight * PARTIAL_CREDIT, 2)
    else:
        awarded = 0.0
    return ItemScore(spec.id, outcome, awarded, weight)


def score(specs: list[ItemSpec], outcomes: dict[uuid.UUID, str | None]) -> ScoreSummary:
    """Score a whole scorecard from per-item raw outcomes (missing ids -> NON_AUDITABLE)."""
    items = [score_item(spec, outcomes.get(spec.id)) for spec in specs]
    awarded = round(sum(i.awarded for i in items), 2)
    possible = round(sum(i.possible for i in items), 2)
    pct = round(awarded / possible * 100, 1) if possible > 0 else None

    by_id = {s.id: s for s in specs}
    hrd_scored = [
        i for i in items if i.possible > 0 and by_id[i.item_id].severity.upper() == "HRD"
    ]
    return ScoreSummary(
        items=items,
        points_awarded=awarded,
        points_possible=possible,
        score_pct=pct,
        hrd_total=len(hrd_scored),
        hrd_failed=sum(1 for i in hrd_scored if i.outcome == "NO"),
    )


def passed(score_pct: float | None, threshold: int) -> bool | None:
    """Pass/fail against the threshold; None when the call was not scored at all."""
    if score_pct is None:
        return None
    return score_pct >= threshold
