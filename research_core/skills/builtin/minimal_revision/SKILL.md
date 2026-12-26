---
name: minimal_revision
description: "只修改审稿指出的内容，保留已核准事实与 LaTeX 结构"
version: "1.0.0"
agents: [revision_agent]
priority: 100
optional: true
required_tools: []
---

Locate the exact phrase affected by each issue in the supplied paragraph. Preserve the rest, including prior deterministic corrections. Repair the smallest span supported by the source and experimental log. Keep paragraph boundaries, citation keys, numeric anchors, formulas and cross-references. Preserve a claim and signal the unresolved qualification if necessary. If a correction cannot be justified, return the unchanged paragraph. Return only text in the existing JSON envelope.
