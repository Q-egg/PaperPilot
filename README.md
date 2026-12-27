# PaperPilot

**基于多智能体协作的科研论文写作与智能审校平台**

把研究思路、实验记录和参考论文交给 PaperPilot。你可以先审大纲，再让不同 Agent 同步查文献、画图、分章写作。读到一条结论时，可以沿着引用回到原文页码。发现问题时，可以只改受影响的段落，保留已经确认的内容。

[启动工作台](#启动工作台) · [系统架构与源码导航](#系统分层架构) · [查看一次纠错过程](#一处错引和一个错误数字) · [查看评测](#测试与评测) · [部署与接口](docs/service.md)

## 系统分层架构

[![PaperPilot 六层架构，展示工作台、应用服务、工作流、Agent、工具和基础设施](assets/architecture.png)](assets/architecture.png)

**从大纲 Agent 开始读代码**　[生成大纲](research_core/agents/outline_agent.py) → [大纲提示词](research_core/prompts/outline_prompt.py) → [注册到工作流](research_core/agents/agent_registry.py) → [审批和并行取材](research_core/workflow/graph.py)。[大纲测试](tests/agents/test_outline_agent.py)覆盖六章校验、检索词筛选和绘图计划。

| 想了解的功能 | 从这里开始 |
| --- | --- |
| 页面、接口与命令行 | [工作台](frontend/README.md) · [FastAPI 路由](server/api/) · [CLI](research_core/__main__.py) |
| 一次请求如何变成任务 | [科研助手](research_core/services/assistant_service.py) · [项目](research_core/services/project_service.py) · [服务端任务](server/services/task_service.py) |
| 谁负责规划、执行与恢复 | [规划器](research_core/workflow/planner.py) · [调度器](research_core/workflow/supervisor.py) · [执行器](research_core/workflow/executor.py) · [检查点](research_core/workflow/checkpoint.py) |
| 如何扩展模型能力 | [Agent](research_core/agents/) · [Prompt](research_core/prompts/) · [Skill 加载与选择](research_core/skills/) · [记忆](research_core/memory/) |
| 检索、生成和交付 | [MCP Server](research_core/mcp/mcp_server.py) · [本地 RAG](research_core/rag/) · [外部文献](research_core/literature/) · [模型](research_core/llm/) · [绘图](research_core/figures/) · [文稿编译](research_core/manuscript/) |
| 数据保存与任务执行 | [存储](server/repositories/) · [Celery](server/workers/) · [计费、重试与追踪](research_core/runtime/) |

### 两种检索如何配合

[检索 Agent](research_core/agents/literature_agent.py) 通过 [MCP Client](research_core/mcp/mcp_client.py) 调用工具。[MCP Server](research_core/mcp/mcp_server.py) 统一注册四个工具、绑定项目和节点身份，校验参数与权限。

| 工具 | 使用范围和返回内容 |
| --- | --- |
| [`search_knowledge_base`](research_core/mcp/tools/search_knowledge_base.py) | 在当前项目的 PDF 中检索，返回可核对的原文、页码和版本。正文补检只走本地路径。 |
| [`search_papers`](research_core/mcp/tools/search_papers.py) | 默认关闭。作者允许联网后，首次检索可用大纲中的公开关键词查询学术平台。题名、摘要、DOI 等标为 `metadata_only`。 |
| [`analyze_experiment`](research_core/mcp/tools/analyze_experiment.py) | 在受限子进程中汇总实验数值。 |
| [`query_database`](research_core/mcp/tools/query_database.py) | 按引用键从当前任务的只读目录核对文献和版本。 |

外部发现的候选论文需要导入可读取的原文，才能用于逐句核验。检索后合并同一篇论文的记录时，本地原文证据优先。许可和调用示例见 [MCP 工具说明](docs/mcp.md)。

### 按需加载 Skill

[25 个内置技能](research_core/skills/builtin/README.md) 覆盖 7 个调用模型的 Agent。基础 Prompt 定义任务与输出格式，[技能选择器](research_core/skills/skill_selector.py) 根据章节、语言、会议模板、图表类型、会话历史和可见证据挑选指导。技能按优先级使用剩余上下文，工具权限由 MCP Server 管理。

| 场景 | 实际加载 |
| --- | --- |
| 相关工作有本地原文 | [文献综合](research_core/skills/builtin/literature_synthesis/SKILL.md) 按方法与评测条件比较，核对每条论断的来源。 |
| 相关工作只有题录或摘要 | [证据缺口](research_core/skills/builtin/evidence_gap/SKILL.md) 标明缺少哪项证据，避免把题录当作原文。 |
| 同一任务包含统计图和示意图 | 统计图使用[数值对齐](research_core/skills/builtin/metric_alignment/SKILL.md)，示意图规划使用[机制图设计](research_core/skills/builtin/scientific_diagram/SKILL.md)。 |
| 审稿与修订 | [论据核查](research_core/skills/builtin/claim_evidence_review/SKILL.md) 定位问题，[最小修订](research_core/skills/builtin/minimal_revision/SKILL.md) 只处理程序未能直接修正的段落。 |

在任务详情查看“技能使用记录”，或执行 `python -m research_core status TASK --view skills --json`。演示模型只返回固定数据。可用[离线对照](benchmarks/skill_eval.py)检查注入范围、输入开销和调用次数。技能参考 UCL-ERL 等项目，详见[来源与许可](research_core/skills/THIRD_PARTY_NOTICES.md)。

## 一篇论文如何在 Agent 之间流转

[![PaperPilot 多智能体协作图。意图识别与改写后，Planner 拆解任务，Supervisor 调度取材、分章写作和审校。蓝线返回检索，红线返回写作。](assets/overview.png)](assets/overview.png)

图中以六章论文为例。实线表示材料和任务的流向，蓝色虚线表示补查原文，红色虚线表示局部修订。点击图片可查看原图。

| 阶段 | 谁负责 | 交给下一步的内容 |
| --- | --- | --- |
| 理解需求 | [意图识别](research_core/agents/intent_agent.py)与[查询改写](research_core/agents/rewrite_agent.py) | 区分全文写作、单章修订、检索、核查、绘图和澄清。改写保留原始数值、引用键和来源限制。意图不明确时先向作者确认。 |
| 安排任务 | [Planner](research_core/workflow/planner.py) 与 [Supervisor](research_core/workflow/supervisor.py) | Planner 把写作计划拆成有依赖关系的任务。Supervisor 检查前置结果、Agent 能力和工具权限，将可以执行的任务分派出去。 |
| 并行取材 | [大纲](research_core/agents/outline_agent.py)、[检索](research_core/agents/literature_agent.py)与[绘图](research_core/agents/plotting_agent.py) | 大纲确定章节范围。检索 Agent 找到原文片段、页码和版本，绘图 Agent 从日志提取数据并生成带图注的图表。已有配图可以直接复用。 |
| 分章写作 | [写作 Agent](research_core/agents/writing_agent.py) | 各章共享研究目标、作者约束和同一版项目记忆，按需读取本章证据与图表。独立章节可并发执行，完成后合成初稿。 |
| 交叉审校 | [审稿](research_core/agents/review_agent.py)与[事实核查](research_core/agents/fact_check_agent.py) | 审稿模型提出问题和修改建议。核查程序逐项比对论点与引文、数值与实验记录，定位到章节和段落，决定补检、修订、暂停或通过。 |

### 一处错引和一个错误数字

[六章联动测试](tests/integration/test_paperpilot.py#L123)在同一份初稿里植入了两处错误。相关工作引用了讲稠密路由的文章来说明稀疏路由，实验章则把日志里的 **91%** 写成了 **97%**。

1. **补查原文。** 审校发现引用与论点不符，检索 Agent 用存在争议的论点改写检索词，补回能支持该句的原文，定位到第 2 页。
2. **只改两处。** Supervisor 把错引交还给相关工作章节，把错误数字交还给实验章节。[修订 Agent](research_core/agents/revision_agent.py) 只改标出的问题段落。
3. **再审整篇。** 核查通过后生成 PDF 和源文件包。测试重新读取 PDF，确认数值恢复为 91%，并逐章对比，验证另外四章与初稿完全一致。

如果补检仍找不到依据，任务会停下来等作者处理。[一次真实模型试写](benchmarks/service_eval/live_paper.py)中，模型额外推断了原文未提及的效率收益。系统暂停定稿，测试脚本通过手工编辑接口修订「相关工作」后完成交付，其他五章保持原样。

## 启动工作台

安装 Python 3.11 和 Docker Compose v2.24 或更新版本。用 PyCharm 打开仓库根目录，右键 [app.py](app.py) 选择 **Run 'app'**。也可以在根目录执行以下命令。

```bash
python app.py
```

macOS 上也可双击[打开科研工作台.command](打开科研工作台.command)。首次运行会准备虚拟环境、本地凭据、编译环境和约 135 MB 的检索模型。五个服务就绪后，启动器会在默认浏览器中自动登录并打开科研助手，无需输入令牌。启动器退出后，服务继续在 Docker 中运行。

登录后 4 小时内，在同一浏览器中刷新或重新打开[工作台](http://127.0.0.1:18080/)可沿用登录状态。退出或过期后，再运行 `app.py` 即可重新登录。服务仍在运行时，也可直接执行 `paper/bin/python scripts/launch.py`。

启动时不会提交写作任务或执行测试。要停止服务并保留数据，在仓库根目录运行 `docker compose --env-file .paper.env stop`。接口检查可按[复现指南](docs/reproduce.md)单独运行。

打开[科研工作台](http://127.0.0.1:18080/)后点击 **运行演示任务**。演示会故意写错一个实验数值，你可以在任务详情里观察核查、修订和复审，最后下载 PDF。演示使用合成文献与固定模型输出，无需付费模型密钥。

使用自己的材料时，在「论文库」导入有文字层的 PDF，在「长期记忆」保存项目约束，再从「科研助手」确认需求和改写预览。全文写作可在计划、大纲、证据和定稿四个位置设置审批。

> [手动部署](docs/service.md)支持自定义端口和已有环境。真实写作需要按 [.env.example](.env.example) 配置模型服务并重启应用。模型会接收相关材料，调用可能计费。启用在线检索后，查询词和文献标识会发送到检索平台。模型密钥放在 `.env`，部署凭据放在 `.paper.env`，请妥善保管。工作台默认仅供本机使用。

## 记忆、检索与恢复

- **短期和长期记忆**　会话保留最近 8 轮，最后写入 24 小时后过期。长期记忆按用户和项目保存作者确认的约束、来源与版本。各章节使用同一份快照，定稿前再次检查版本，避免把新旧要求混在一篇稿件里。
- **文献检索与核验**　对 PDF 按页和章节切片，融合 BM25、字符 TF-IDF 与多语言 E5 的候选结果。检索命中后还要核对原文。只有题名或 DOI 不能证明论点，转述、翻译和歧义内容需要人工复核。
- **工具权限和故障恢复**　MCP 工具按角色授权并校验参数。临时失败按操作限次重试、退避和熔断。意图和改写服务不可用时分别回退到规则和模板。任务中断后先校验已完成的产物，再从缺失的节点续跑。证据或图表缺失时只保留带说明的草稿。

服务版由 FastAPI 接收任务并通过 SSE 推送进度。LangGraph 编排工作流，Celery 执行任务。MySQL 8.4 的 `paper` 库保存任务、检查点和长期记忆，Redis 保存短期会话并承载队列，Chroma 保存文献向量。运行后可打开[本机接口文档](http://127.0.0.1:18080/docs)。

## 测试与评测

| 验证内容 | 结果 | 数据与边界 |
| --- | --- | --- |
| 离线回归与接口 | [221/221 项回归](benchmarks/verify.py)，[33/33 项接口检查](benchmarks/service_eval/contracts.py) | 使用固定模型、本地 HTTP 服务和实际编译器。两套检查分别计数。 |
| 意图识别 | 本地规则 49/60，历史模型与规则兜底回放 59/60 | [60 条中英文合成请求](benchmarks/blind_intake.json)，首轮含 4 条限流降级。 |
| 混合检索 | 前 1 条命中 35/48，前 3 条命中 45/48，前 5 条命中 48/48 | [独立留出集](benchmarks/service_eval/holdout.json)含 32 篇短文。跨语言查询首位命中 11/24，仍容易受到同语言干扰项影响。 |
| 并发与恢复 | 同一任务 8 路并发只启动 1 次工作流。另一次故障注入中，进程终止后 46.7 秒完成接管与交付。 | [单机负载测试](benchmarks/service_eval/load.py)与[故障注入](benchmarks/service_eval/faults.py)，使用合成任务和 45 秒租约。 |

[复现指南](docs/reproduce.md)列出了离线测试、合成数据、独立留出集、故障注入和可选的真实模型评测。模型数据来自冻结的评测记录，其余指标可用本机验收命令复测。用时与真实模型输出会随环境变化。

## 文档

- [服务部署与 API](docs/service.md) · [工作流与检查点](docs/workflow.md) · [工具权限](docs/mcp.md) · [重试、熔断与追踪](docs/reliability.md)
- [科研助手与记忆](docs/assistant.md) · [证据与事实核查](docs/quality.md) · [命令行](docs/cli.md) · [科研工作台](frontend/README.md)

## 许可与致谢

本项目遵循 [Apache License 2.0](LICENSE)，保留 [PaperOrchestra](https://arxiv.org/abs/2604.05018) 的原作者署名和许可声明。感谢 Google Cloud AI Research 的 Yiwen Song、Yale Song、Tomas Pfister 和 Jinsung Yoon。本项目未获 Google 官方支持。

<details>
<summary>引用上游论文</summary>

```bibtex
@article{song2026paperorchestra,
  title={PaperOrchestra: A Multi-Agent Framework for Automated AI Research Paper Writing},
  author={Song, Yiwen and Song, Yale and Pfister, Tomas and Yoon, Jinsung},
  journal={arXiv preprint arXiv:2604.05018},
  year={2026}
}
```

</details>
