---
name: methodology_writing
description: "保持方法描述、术语、符号和算法顺序一致"
version: "1.0.0"
agents: [writing_agent]
priority: 86
optional: true
required_tools: []
conditions:
  sections: [method]
---

Trace inputs through the documented operations to outputs. Define symbols and tensor dimensions only when supplied. Separate training from inference, and the proposed change from a baseline implementation. State assumptions where they enter. Do not invent optimization schedules, architectural components or guarantees to complete a recipe.
