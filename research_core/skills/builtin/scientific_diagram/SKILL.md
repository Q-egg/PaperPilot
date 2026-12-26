---
name: scientific_diagram
description: "依据给定材料规划科研示意图的信息流"
version: "1.0.0"
agents: [plotting_agent]
priority: 98
optional: true
required_tools: []
conditions:
  plot_types: [diagram]
---

Choose one mechanism the illustration must explain. Describe the input and output, then each documented transformation in order. Specify arrow direction and the meaning of distinct connector types. Keep repeated modules visually consistent. Separate training and inference only when the supplied sources describe them. Avoid implied components, invented performance labels, decorative plots and author identifiers. Deliver the requested diagram description.
