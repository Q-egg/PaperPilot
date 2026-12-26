---
name: literature_search_strategy
description: "从研究问题生成互补、适合公开检索的关键词"
version: "1.0.0"
agents: [outline_agent]
priority: 95
optional: true
required_tools: []
resources: [examples/query_scope.md]
---

Fill queries with at most four distinct, short academic phrases in English. Derive them from the general task, a precise method or alias, a contrasting baseline and a relevant evaluation concept. Drop redundant variants. Omit internal codenames, unpublished measurements, people, local paths and private dataset identifiers.
Return [] if no term can safely be made public. The retrieval stage owns provider selection, network consent and date filters. Never claim the search has already happened.
