---
name: experiment_reporting
description: "核对实验比较条件、指标方向和数值单位"
version: "1.0.0"
agents: [writing_agent]
priority: 96
optional: true
required_tools: []
conditions:
  sections: [experiments]
---

Bind each result to method, dataset split, metric, unit and protocol. Keep reported values in their original units. Distinguish absolute percentage-point differences from relative improvement. State a comparison only for matching settings, without manufacturing derived numbers. Preserve negative results. Do not infer significance, variance, robustness or efficiency without the necessary measurements.
