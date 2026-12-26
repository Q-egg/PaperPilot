---
name: evidence_gap
description: "没有可核验片段时保留缺口，避免误用元数据"
version: "1.0.0"
agents: [writing_agent]
priority: 95
optional: true
required_tools: []
conditions:
  sections: [introduction, related]
  requires_evidence: false
---

There is no usable passage for this section. Restrict prose to the author's supplied motivation and scope. State specifically which comparison or attribution needs evidence in the manuscript language. Omit unsupported author attributions and citation keys. A title, URL or abstract cannot substitute for the missing passage.
