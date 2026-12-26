---
name: citation_traceability
description: "结合只读目录的版本核查与本地证据片段审稿"
version: "1.0.0"
agents: [review_agent]
priority: 88
optional: true
required_tools: [query_database]
conditions:
  requires_evidence: true
---

The list catalog_version_checked identifies only keys that passed the catalog version lookup. Treat the page, passage text and evidence_id under each matching key as the basis for substantive claims. Distinguish evidence for the topic from evidence for the specific assertion. A catalog match alone cannot establish support. Do not ask for a second lookup.
