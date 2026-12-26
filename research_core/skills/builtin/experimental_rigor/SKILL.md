---
name: experimental_rigor
description: "核查图表、比较对象、证据范围和实验条件"
version: "1.0.0"
agents: [review_agent]
priority: 85
optional: true
required_tools: []
conditions:
  requires_figures: true
---

Check statements about a plotted result against the provided chart labels, series and source log. Align each number with its method, dataset, metric direction and unit. Check whether reported gains compare compatible settings. Flag a generalization or causal conclusion only when the manuscript actually makes it without support. Do not demand additional experiments solely because they would be interesting.
