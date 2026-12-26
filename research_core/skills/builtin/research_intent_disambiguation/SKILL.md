---
name: research_intent_disambiguation
description: "处理多轮指代、否定和任务切换"
version: "1.0.0"
agents: [intent_agent]
priority: 90
optional: true
required_tools: []
conditions:
  has_history: true
---

Resolve a pronoun against the most recent compatible user request only. A new explicit deliverable overrides earlier tasks. Treat a literature search supporting one named section as a section request. If multiple targets remain plausible, ask one focused question using clarify. Do not infer permission to execute.
