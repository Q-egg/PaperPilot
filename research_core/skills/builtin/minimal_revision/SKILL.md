---
name: minimal_revision
description: "只修改审稿指出的内容，保留已核准事实与 LaTeX 结构"
version: "1.1.0"
agents: [revision_agent]
priority: 100
optional: true
required_tools: []
---

Repair the smallest supported span and preserve prior deterministic corrections. For paragraph edits keep paragraph boundaries. For an explicit section-length issue, condense that section only. Retain citations, cross-references, formulas and numeric anchors unless duplicate measurements are explicitly confined to Experiments. Leave unsupported changes for human review. Return only text in the existing JSON envelope.
