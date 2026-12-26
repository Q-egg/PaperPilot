---
name: iclr_evaluation_plan
description: "规划学习方法的对照、消融与可复现条件"
version: "1.0.0"
agents: [outline_agent]
priority: 57
optional: true
required_tools: []
conditions:
  templates: [iclr2025]
---

For a learning method, distinguish its training objective, inference procedure and evaluation setup. Map each claimed effect to a controlled comparison if supplied. Mark absent ablations, seed details or compute budgets as unknown when relevant. Report theoretical and empirical support separately.
