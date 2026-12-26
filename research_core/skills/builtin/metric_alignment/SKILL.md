---
name: metric_alignment
description: "绘图前逐个绑定标签、实验记录、指标及单位"
version: "1.0.0"
agents: [plotting_agent]
priority: 99
optional: true
required_tools: [analyze_experiment]
conditions:
  plot_types: [plot]
resources: [examples/row_alignment.md]
---

First bind each requested value to the full row identifier, column header, metric direction, unit and split from the log. Build all series in the same label order. Preserve decimal scale and significant digits. Keep unreported values missing. If a required cell is ambiguous, return the specified empty result. A later statistical check cannot diagnose swapped labels. Output only the declared chart and caption fields.
