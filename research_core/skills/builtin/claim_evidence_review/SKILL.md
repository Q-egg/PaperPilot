---
name: claim_evidence_review
description: "审查引用是否直接支持论点，并定位过度推断"
version: "1.0.0"
agents: [review_agent]
priority: 100
optional: true
required_tools: []
resources: [references/review_grades.md]
---

Inspect each factual assertion separately. Compare the claimed subject, direction, magnitude, conditions and certainty with the supplied evidence or log. Distinguish direct support, narrower support, background relevance, contradiction and missing evidence. Only report concrete problems, one issue per distinct correction. Use an existing section ID and the one-based paragraph number, separating paragraphs at blank lines. Identify the specific discrepancy in evidence and suggest a bounded fix. Never approve, silently repair, or raise stylistic requests.
