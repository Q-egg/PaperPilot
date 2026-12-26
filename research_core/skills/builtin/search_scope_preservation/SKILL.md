---
name: search_scope_preservation
description: "区分检索范围和核验对象"
version: "1.0.0"
agents: [rewrite_agent]
priority: 65
optional: true
required_tools: []
conditions:
  intents: [search, verify]
---

Keep the scope of each source filter separate from the question being investigated. For verification, preserve the exact claim to check without presupposing the verdict. Keep a restriction to a supplied PDF, library, year range or venue intact. Preserve the requested count and order if present.
