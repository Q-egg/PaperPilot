---
name: cvpr_visual_evidence
description: "为视觉论文区分定性示例与量化验证"
version: "1.0.0"
agents: [outline_agent]
priority: 57
optional: true
required_tools: []
conditions:
  templates: [cvpr2025]
---

For this template, distinguish qualitative observations from benchmark measurements. Where visual comparisons are provided, plan matching inputs, conditions and failure cases. Never infer dataset-wide superiority from selected examples. Keep affiliations, private project names and identifying URLs out of the outline.
