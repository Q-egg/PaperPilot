---
name: research_request_refinement
description: "保留科研请求中的硬性限制、偏好及逐项要求"
version: "1.0.0"
agents: [rewrite_agent]
priority: 97
optional: true
required_tools: []
conditions:
  intents: [paper, section, search, verify, plot]
---

Preserve the exact requested deliverable and target section. Carry each condition with its original subject and quantifier. In particular, a test that every paper must pass cannot become a requirement on the collection as a whole. Preserve preferences as optional, strict inequalities as strict, and local-only restrictions as binding. Use only terms present in the request or a valid antecedent for keywords.
