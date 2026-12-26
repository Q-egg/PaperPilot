---
name: abstract_writing
description: "摘要中只呈现已有依据的问题、方法与主要发现"
version: "1.0.0"
agents: [writing_agent]
priority: 90
optional: true
required_tools: []
conditions:
  sections: [abstract]
---

Write a compact standalone abstract. State the specific problem and proposed change, then the most informative measured result and its evaluation boundary. Preserve the dataset or split if supplied. When results are pending, state the limited scope instead of forecasting gains. Avoid references to later sections and unseen figures.
