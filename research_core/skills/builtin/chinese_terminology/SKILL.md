---
name: chinese_terminology
description: "中文稿中统一专有名词、单位和原文引语"
version: "1.0.0"
agents: [writing_agent, revision_agent]
priority: 42
optional: true
required_tools: []
conditions:
  languages: [zh]
---

Use one Chinese term per concept throughout the passage. Keep model names, symbols, units and citation keys unchanged. Label any translation as a paraphrase. Direct quotations retain the source wording. Never turn a translated summary into a purported verbatim quotation.
