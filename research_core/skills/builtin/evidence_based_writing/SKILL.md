---
name: evidence_based_writing
description: "逐句核对论据、引用键与结论范围"
version: "1.0.0"
agents: [writing_agent]
priority: 100
optional: true
required_tools: []
resources: [examples/claim_boundary.md]
---

Before drafting, classify each planned assertion as a direct observation, a source-backed statement or an interpretation. Match observations to the logged method, metric and evaluation setting. Bind literature statements to exact passages provided for this section, using only their supplied citation keys. Keep inferences explicitly conditional.
If one sentence mixes a supported mechanism with an unmeasured benefit, separate them and leave the missing evidence visible. Do not fill a gap with a plausible number or a metadata-only source. Return only the requested LaTeX body in the original JSON field.
