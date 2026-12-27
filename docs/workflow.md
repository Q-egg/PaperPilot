# 可恢复工作流接口

从仓库根目录运行。状态根目录仅供同一受信任应用使用，需持久保存，勿作为静态目录公开。用户和项目 ID 由已认证的调用方传入。

```python
from research_core.workflow import Workflow, Settings

wf = Workflow(root=state_root, handlers={
    "outline": outline, "search": search, "plot": plot,
    "write": write, "review": review, "compile": compile_pdf,
    "supplement": supplement, "revise": revise,
}, settings=Settings(approvals=("plan", "outline", "evidence", "final")))

owner = {"user": "local", "project": "default"}
report = await wf.run("task1", {"goal": "研究问题", "experimental_log": "A 42, B 45",
                                "figures": [], "use_plotting": True}, **owner)
report = wf.status("task1", **owner)
impact = wf.preview("task1", {"sections": {"method": "新研究范围"}}, **owner)
wf.decide("task1", "approve", note="计划已核准", **owner)
report = await wf.run("task1", None, **owner)
```

- 各接口的 `user='local', project='default'` 均为仅限关键字参数。重启后以相同根目录、身份与任务 ID 调用 `run(task_id, None)` 即可续跑。任务阻塞在审批点时，多次运行只返回等待状态。传入新的完整输入可更新计划。新任务需要非空 `goal`、`experimental_log` 字符串，材料缺失时保存为 `paused` 并给出原因。
- `inputs` 是 JSON 对象，可带其他字段。可传 `sections` 字典，按章节 ID 覆盖大纲的范围。传 `figures=[{"path": "/absolute/figure.png", "caption": "图注"}]` 时直接跳过绘图。未提供图片默认绘图。可传 `expires_at` 为 Unix 秒数，过期后停止调度。
- `wf.status(task_id)` 和 `await wf.run(task_id, inputs=None)` 都返回 JSON 对象。含 `task_id/user/project/plan_version/inputs/settings/plan/status/waiting/reason/results/nodes/budget/events/approvals/gaps`。状态可取 `running, waiting, paused, rejected, cancelled, expired, failed, draft, completed`。`waiting` 为审批点名称或 `None`。`budget` 含 `cost, tokens, retries, attempts, elapsed, rounds, cache_hits, cache_misses`。续跑复用已完成节点时计入 checkpoint 命中，另行记录为 `resumed`。
- `wf.preview(task_id, changes)` 预览变更，返回 `nodes`、`artifacts`、`estimated_cost`、`diff`。`wf.decide(task_id, decision, changes=None, note='')` 记录审批、版本差异或人工操作并返回报告，随后显式续跑。可选 `decision` 为 `approve`（通过当前审批）、`edit`（应用变更并重新核准受影响审批点）、`reject`（驳回）、`pause`（暂停运行）。`wf.cancel(task_id)` 终止任务。可选关键字 `expected_version` 防止老计划上的操作覆盖新计划。
- `changes` 以输入字段名为键。特殊字段 `sections: {id: 新范围}` 局部覆盖，`manual: {id: 正文字符串}` 保护人工写作，传 `null` 解除对应章节保护，`outline: {...}`、`evidence: {...}` 分别替换整份大纲和检索结果（保留校验）。手工内容会重新审稿，不自动覆盖。驳回后以 `edit` 修改再续跑。

## 节点契约

处理器接收一个 `ctx`，同步或异步返回 JSON 对象。字段包括 `ctx.root`、`ctx.workdir`（Path，当前尝试专属目录）、`task_id/user/project/key/agent/node`、`inputs`、`results`、`section`（章节 ID 或 None）、`scope`（章节范围）、`round`（从 0 开始）、`deadline`（单调时钟绝对秒数）、`cancelled()`。节点已进入可靠性网关的上下文。只向本次 `ctx.workdir` 写入生成物，通过 `_files` 声明需校验的非空文件绝对路径。同步阻塞调用应使用 `deadline` 和 `cancelled()` 及时退出。

| 节点 | ctx.results 可用数据 | 返回约定 |
| --- | --- | --- |
| outline | 无 | `{"sections": {"章节ID": "研究范围"}, ...}`，至少一章 |
| search | outline | 检索结果字典 |
| plot | outline | `{"figures": [...], "_files": [...]}`。有图时引擎直接构造该结果 |
| write | outline, search, plot | 当前章节 `{"text": "正文", ...}`，独立章节并发 |
| review | outline, search, plot, write（章节 ID 到写作结果） | `{"action": "accept" 或 "supplement" 或 "revise" 或 "pause", "sections": ["受影响的章节ID"], "reason": "说明", ...}` |
| supplement | 同 review，另含 review 请求 | 与原检索结果合并后的完整 search 字典，用于重新核查 |
| revise | 同 supplement | 与 write 一致，只返回当前章节修订结果 |
| compile | 所有最终结果含 review | 返回编译信息和 `_files`，供下一次校验 |

- 保留字段 `_gaps: ["缺口说明"]` 表示降级，允许先完成草稿和审稿，存在缺口时禁止编译定稿。降级节点下次续跑重新执行。写入 `_usage: {"cost":0.01,"tokens":42,"retries":0}` 仅用于未经过网关的额外用量，已通过网关的费用会自动统计，请勿重复填报。
- `ctx.results["write"]` 始终按章节 ID 索引。每次补检替换 `search`，局部修订更新受影响的 `write`，核查后再决定下一步。正文、审稿和补检的旧版本均保留于任务产物目录。
- `Settings` 使用 JSON 可序列化字段。默认 `max_rounds=3, timeout=3600, node_timeout=600, max_cost=None, approvals=(), concurrency=4, per_user=2, cache_ttl=86400, model='default', prompt_version='1', data_version='1', estimates={}`，时间单位均为秒。`estimates` 形如 `{"write":0.03, "search":0.01}`，提供预估单次价格。费用上限和持续时间覆盖整个任务，审批等待时间不计入活跃时长。设置并发数为 1 即串行执行。新建任务时保存配置，续跑时读取原配置。模型或提示词、数据版本变更应明确更新当前输入中对应的 `model, prompt_version, data_version`，会使相关缓存失效。

## 作用域与失效范围

`ctx.results` 是传给当前节点的独立副本。图中一个分支修改自己的对象不会改变其他节点的输入。`ctx.previous` 提供上次降级输出，适合逐图检查并复用已有结果。若绘图产物中仅部分文件损坏，该字段只包含清单与校验和一致的图片。处理器应把复用的文件复制到本次专属目录。

| 变更 | 首先失效的节点 |
| --- | --- |
| 研究目标、实验日志、长期记忆版本、模型、提示词或数据版本 | 依赖这些材料的生成节点 |
| `sections[id]` 或 `manual[id]` | 对应章节的写作节点。手工正文直接替代生成结果 |
| `library_version`、`online_search`、`cutoff` | 文献检索 |
| `figures`、`use_plotting`、`image_model`、`critic_rounds` | 绘图或自带配图校验 |
| `prompt_limits[node]` | 对应的模型节点 |
| `evidence_approvals` | 事实核查、关联的修订和编译 |

大纲可返回 `dependencies`，也可通过输入覆盖。例如 `{"intro":["search"], "results":["plot"], "method":[]}` 分别表示只消费检索结果、只消费图片、两者均不消费。未声明的章节按两者都需要处理。检索与绘图使用共享大纲，章节范围覆盖只传给该章写作和后续核查。若缺少某项证据，审稿节点请求补检。变更预览列出可能受影响的节点，实际续跑还会按上游内容摘要决定是否复用。补检会触发新的核查，必要时再修订相应章节。

仅 `outline, search, plot, write, supplement, revise` 的完整结果参与同一用户、同一项目内的跨任务缓存。人工输入、降级结果、审稿和编译不会直接作为其他任务的缓存。每条缓存含写入时间和期限。即使命中也会校验文件内容，按当前任务复制产物并重映射路径。相同输入并发到达时同一缓存键只允许一个执行者，等待方在获得锁后重新检查缓存。断点复用和新任务的缓存命中分别计数。

### 审稿与缓存的一致性

保存手工正文后，工作台和科研助手都优先读取这份正文。之前的核验结果会标记为待复查，旧定稿不再作为当前版本下载。继续执行后，审稿和事实核查在同一轮共享引文核验结果。审稿期间若文献版本改变，任务暂停。定稿前后仍分别校验文献版本。

证据审批记录只进入审稿与修订提示词。更新审批记录不会触发无关的大纲、绘图和章节重写。基础语言规则、输入策略与示意图提示词参与提示词版本计算。升级提示词后续跑旧任务，受影响的生成节点可能重新执行。复用 MCP 会话仅限同一节点，每次调用仍经过权限、参数与用量检查。每个查询优先保留本地原文，六个名额用满时跳过外部搜索。

### 自动修订的停止条件

通常只修订有问题的段落。作者明确指定整章句数或内容放置范围时，可对该章节整体改写。受人工保护的章节不自动改写，候选稿须保留核验所需引用和标记。若未改变正文且原有程序核验问题仍在，流程会暂停并说明原因。后续复审发现相同正文和同类问题重复出现也会提前停止。修订上限仍然有效。

### 缓存回收

服务端每小时检查项目工作目录，CLI 在启动任务时按项目检查，每小时至多一次。只在取得对应锁后移除过期的共享缓存索引。清理未发布的临时目录还要求有系统创建的 `.unpublished` 标记、已超过七天、任务没有占用运行锁，且目录内没有已发布的结果清单、草稿和源码包。

缓存失效不会删除已发布的节点产物、手工稿、任务历史、定稿、写入回执或无标记的旧目录。旧项目的完整归档需要单独管理。

## 扩展调度

`Workflow(..., agents=[Agent("local-search", {"search": local_search}, {"search": ("local-db",)})], tool_available=available)` 可注册备选处理器，`available(tool_name)` 返回布尔值。Supervisor 先检查前置节点状态，再根据能力和工具可用性分配执行者。可用的默认处理器优先。分配理由记录在 `events` 中。缺少替代能力时暂停，避免未经授权切换服务。主模型切换授权与并发、限流策略由[可靠性网关](reliability.md)负责。

`plan` 是当前已展开的 DAG，包含目标、节点、依赖、作用域、工具、执行人、预算和完成条件。每次补检或修订追加新一代节点，再把编译依赖指向新核查。生成大纲前用一个占位节点表示章节写作。计划中的 `tools` 与 `optional_tools` 声明 MCP 工具，`resources` 声明模型、编译等内部依赖。授权以 [MCP Server](../research_core/mcp/mcp_server.py) 的角色权限和实际分配为准。节点 ID 如 `write:method`、`supplement:1`、`review:1`、`revise:2:method`。人工编辑按版本归档，自动修订按轮次记录。

## 部署和恢复限制

- 持久化依赖本机 POSIX 文件系统的原子替换和 `flock`，适合 macOS/Linux 同机多进程。所有进程共享同一个状态根目录并使用一致的并发配额。跨机器部署需要另行提供具有同等互斥和原子提交语义的存储。
- LangGraph 负责节点依赖、并行分支和条件路由。分支分别先写产物并校验，再独立提交检查点，避免一条分支退出时丢失已经结束的同轮工作。下次执行会从图入口重建状态，已完成且输入未变的节点不再发起外部请求。
- 持久化的运行序号 `epoch` 负责拒绝已取消或旧版本的发布。同步 SDK 如果不支持中止，旧调用可能要等到自身超时才能释放资源。网关仍会保留对应占用并核对写入回执。新任务不会采纳其过期输出。
- 每个任务的根目录由用户、项目和任务标识摘要确定。检查点包含源材料、审批记录、状态和版本差异。它是私有应用数据。对外诊断仅使用元数据。通过 `python -m research_core status TASK` 或同项目下的 API 查询，勿手工编辑检查点。
