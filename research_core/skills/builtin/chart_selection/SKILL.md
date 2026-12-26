---
name: chart_selection
description: "根据实验数据类型选择可渲染的统计图"
version: "1.0.0"
agents: [plotting_agent]
priority: 76
optional: true
required_tools: []
conditions:
  plot_types: [plot]
---

Use a bar chart for a comparison of named methods, a line for an ordered progression and a scatter plot for paired numeric quantities. Choose radar only for at least three comparable axes on a common scale. Put the exact metric and unit in y_label and avoid unsupported interpretations in the caption. Do not emit plotting code.
