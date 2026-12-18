"""Judge + routing (Phase 5, §7.3).

  * schema.py    — structured judge output (verdicts + objections), schema-validated.
  * routing.py   — the routing layer (pure §7.3): escalate / flag / circuit-breaker.
  * client.py    — JudgeClient Protocol + stub + Gemini structured-output judge.
  * service.py   — judge a call: load → evaluate → route → assemble + persist report.
"""
