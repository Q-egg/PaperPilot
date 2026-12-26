---
name: figure_interpretation
description: "有图时在实验章节核对图注、系列和统计摘要"
version: "1.0.0"
agents: [writing_agent]
priority: 77
optional: true
required_tools: []
conditions:
  sections: [experiments]
  requires_figures: true
---

Use the supplied caption and chart, if present, to name the precise comparison shown. Match each series to its own ordered labels and consult its corresponding summaries entry as a consistency check. A mean across different methods is not a repeated-run estimate. A caption alone cannot establish an unlisted number. Let the manuscript builder insert the image.
