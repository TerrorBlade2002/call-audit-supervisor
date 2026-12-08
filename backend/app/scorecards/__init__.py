"""Short QA scorecards: weighted, incentive-linked scoring of a call.

* ``templates`` — built-in per-process scorecards a supervisor starts from.
* ``service``   — builder CRUD, versioning, the one-in-use-per-portfolio rule.
* ``scoring``   — the deterministic maths (the model reports outcomes; code computes points).
* ``audit``     — runs the quick-audit agent for a call and stores the result.
* ``insights``  — aggregates over stored audits + the "ask a question" grounding digest.
"""
