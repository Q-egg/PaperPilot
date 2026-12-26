---
name: literature_synthesis
description: "有原文时按研究问题组织相关工作"
version: "1.0.0"
agents: [writing_agent]
priority: 93
optional: true
required_tools: []
conditions:
  sections: [related]
  requires_evidence: true
resources: [references/comparison.md]
---

Group available passages by problem, method or evaluation setting. For each group explain what the available sources establish and which distinction matters for the current work. Compare only like conditions. Keep each citation next to its own claim. A gap in these retrieved passages does not establish a gap in the entire field.
