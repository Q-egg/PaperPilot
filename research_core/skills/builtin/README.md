# 内置科研技能

[技能管理器](../skill_manager.py) 在模型请求前按场景选择短指令。基础 Prompt 保留角色、输出格式及输入安全规则。技能提供操作方法。检索、统计和查证经 [MCP Server](../../mcp/mcp_server.py) 统一执行，技能无权调用脚本、改变网络设置或扩大节点权限。

## 技能目录

| 技能 | Agent | 适用条件或工具 | 用途 |
| --- | --- | --- | --- |
| [paper_outlining](paper_outlining/SKILL.md) | 大纲 | 通用 | 让六章范围、贡献和验证计划互相对应 |
| [literature_search_strategy](literature_search_strategy/SKILL.md) | 大纲 | 通用 | 从研究问题生成互补、适合公开检索的关键词 |
| [figure_planning](figure_planning/SKILL.md) | 大纲 | 通用 | 为方法与实验分配必要的图表 |
| [cvpr_visual_evidence](cvpr_visual_evidence/SKILL.md) | 大纲 | 模板 cvpr2025 | 为视觉论文区分定性示例与量化验证 |
| [iclr_evaluation_plan](iclr_evaluation_plan/SKILL.md) | 大纲 | 模板 iclr2025 | 规划学习方法的对照、消融与可复现条件 |
| [research_intent_disambiguation](research_intent_disambiguation/SKILL.md) | 意图识别 | 已有会话历史 | 处理多轮指代、否定和任务切换 |
| [research_request_refinement](research_request_refinement/SKILL.md) | 改写 | 意图 paper / section / search / verify / plot | 保留科研请求中的硬性限制、偏好及逐项要求 |
| [search_scope_preservation](search_scope_preservation/SKILL.md) | 改写 | 意图 search / verify | 区分检索范围和核验对象 |
| [evidence_based_writing](evidence_based_writing/SKILL.md) | 写作 | 通用 | 逐句核对论据、引用键与结论范围 |
| [abstract_writing](abstract_writing/SKILL.md) | 写作 | 章节 abstract | 摘要中只呈现已有依据的问题、方法与主要发现 |
| [introduction_writing](introduction_writing/SKILL.md) | 写作 | 章节 introduction | 用引言连接研究动机、已有方法与待验证贡献 |
| [literature_synthesis](literature_synthesis/SKILL.md) | 写作 | 章节 related，有原文片段 | 有原文时按研究问题组织相关工作 |
| [evidence_gap](evidence_gap/SKILL.md) | 写作 | 章节 introduction / related，无原文片段 | 没有可核验片段时保留缺口，避免误用元数据 |
| [methodology_writing](methodology_writing/SKILL.md) | 写作 | 章节 method | 保持方法描述、术语、符号和算法顺序一致 |
| [experiment_reporting](experiment_reporting/SKILL.md) | 写作 | 章节 experiments | 核对实验比较条件、指标方向和数值单位 |
| [figure_interpretation](figure_interpretation/SKILL.md) | 写作 | 章节 experiments，有图 | 有图时在实验章节核对图注、系列和统计摘要 |
| [conclusion_writing](conclusion_writing/SKILL.md) | 写作 | 章节 conclusion | 约束结论的推广范围与局限性 |
| [chinese_terminology](chinese_terminology/SKILL.md) | 写作、修订 | 语言 zh | 中文稿中统一专有名词、单位和原文引语 |
| [claim_evidence_review](claim_evidence_review/SKILL.md) | 审稿 | 通用 | 审查引用是否直接支持论点，并定位过度推断 |
| [citation_traceability](citation_traceability/SKILL.md) | 审稿 | 有原文片段，query_database | 结合只读目录的版本核查与本地证据片段审稿 |
| [experimental_rigor](experimental_rigor/SKILL.md) | 审稿 | 有图 | 核查图表、比较对象、证据范围和实验条件 |
| [minimal_revision](minimal_revision/SKILL.md) | 修订 | 通用 | 只修改审稿指出的内容，保留已核准事实与 LaTeX 结构 |
| [metric_alignment](metric_alignment/SKILL.md) | 绘图 | 图形 plot，analyze_experiment | 绘图前逐个绑定标签、实验记录、指标及单位 |
| [chart_selection](chart_selection/SKILL.md) | 绘图 | 图形 plot | 根据实验数据类型选择可渲染的统计图 |
| [scientific_diagram](scientific_diagram/SKILL.md) | 绘图 | 图形 diagram | 依据给定材料规划科研示意图的信息流 |

方法主要参考 UCL-ERL 的科研技能，结合 K-Dense、Iris、ResearchStudio、Amplify 和 LaTeX 局部修订流程改写。原仓库、固定版本、适配关系及许可见[来源清单](../THIRD_PARTY_NOTICES.md)。

## 一篇论文如何匹配

- 大纲按模板加载对应的规划技能，输出仍为六个章节、一组公开检索词和图表计划。检索 Agent 读取最多四条有效查询。联网必须由作者开启，正文补检只访问本地。
- 相关工作章节有可见的原文片段时使用 `literature_synthesis`。只有标题、摘要或 DOI 时使用 `evidence_gap`。同一篇论文的方法章没有检索依赖时不会接收原文、引文或上述两项指导。
- 每张图独立选择技能。统计图从实验日志提取各系列并交给 `analyze_experiment` 计算摘要。写作和审稿使用这些摘要核对数据。示意图仅在描述规划阶段加载 `scientific_diagram`，其后的生图与评图仍执行各自的专用提示词。
- 审稿时 `query_database` 核对目录版本，原文片段用于判断内容。程序继续检查引用键、数字、图表和人工保护。能精确替换的错误优先由程序处理，确需模型修改时才注入修订指导。
- 意图识别和改写使用各自的场景。纯规则预览跳过技能注入。工作台演示的固定响应没有调用真实模型，也不计作技能推理效果。

## 添加项目技能

在本目录创建独立子目录，文件名固定为 `SKILL.md`。目录名与 `name` 相同。以下示例只演示格式。如需引用附属文件，请先创建对应的 Markdown。

```markdown
---
name: method_boundaries
description: "在中文方法章中区分训练与推理"
version: "1.0.0"
agents: [writing_agent]
priority: 80
optional: true
conditions:
  sections: [method]
  languages: [zh]
required_tools: []
resources: [references/terms.md, examples/contrast.md]
---

区分训练与推理各自可用的输入，沿用材料中的变量名。材料未提供的超参数留作待补信息。
```

- `agents` 允许 `intent_agent`、`rewrite_agent`、`outline_agent`、`writing_agent`、`plotting_agent`、`review_agent`、`revision_agent`。文献检索和程序事实核查没有独立推理调用。
- `conditions` 中不同维度要同时满足，同一列表中任一值命中即可。列表支持 `sections`、`plot_types`（`plot` 或 `diagram`）、`templates`、`languages`、`intents`。布尔条件包括 `has_history`、`requires_evidence` 和 `requires_figures`。未知场景不会命中指定条件。是否有证据或图表按当前调用实际能看到的材料判断。
- `required_tools` 必须同时满足角色授权和实际分配。此字段不会触发工具调用。需要公开搜索结果的写作指导应使用上游传入的材料。
- `priority` 为 0 至 100 的整数，默认 50。必选技能先装入，再按优先级从高到低选择可选技能。同优先级按名称排序。`optional` 默认为 false，内置技能均设为 true。预算不足时跳过整条可选指令，保留作者输入与关键证据。必选内容自身超限会触发预算错误。
- 仅信任安装目录。主文件和每份资源各不超过 64 KiB。可声明至多 8 份 `references/*.md` 或 `examples/*.md`，文件名使用字母、数字、下划线或连字符。加载器拒绝链接和越级路径。项目实例在发现阶段读取技能并记录资源摘要，按需载入匹配技能的附属正文。先装入主要指导，再按剩余空间附加参考材料。
- 默认每次生成最多为可选技能和参考资料分配 4096 计量单位，助手意图和改写分配 1536。默认计量器按 UTF-8 字节保守估算，不能据此直接计算模型费用。

## 复验与排查

更新技能后重新创建 `Project`。容器部署时重新构建并启动 API 和 Worker。工作流按匹配内容、版本和节点依赖判断缓存是否有效，章节技能的修改只影响相关章节和需要重新核查的下游内容。任务已处于审批状态时，按原有审批流程显式续跑。

```bash
python -m research_core status study-01 --view skills --json
python -m unittest discover -s tests/skills -v
python -m benchmarks.skill_eval --output local-results/skills.json
```

`skills` 记录技能名、版本、因预算跳过的技能、参考材料数量和用量。缓存命中时展示生成缓存的原始记录。技能正文和参考文件内容不作为跟踪字段写入检查点。离线评测分别使用空技能库、仅按角色和工具匹配、按完整场景匹配。三个分组使用固定回答，可检查调用行为及输入开销。写作质量需另行盲评。
