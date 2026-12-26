# 调用可靠性与诊断

写作流程的每个节点在 `research_core.runtime.reliability.execution_scope` 中运行。一个服务的所有任务和进程要共享同一个本机状态根目录。SQLite 保存额度预留、熔断、每次尝试、写入回执与工作流结果。工作流和工具代码不再另行重试。服务版用 MySQL 记录调用，Redis 负责公开文献缓存。

## 工作流接口

```python
from research_core.runtime.reliability import (
    GatewayError, dashboard, degrade, execution_scope, record_outcome, stats,
)

with execution_scope(root=state_dir, task_id=task, user_id=user, project_id=project,
                     node="search", version=input_hash, deadline=deadline,
                     max_cost=budget, cancelled=is_cancelled):
    # client 已由调用侧绑定当前项目和节点。
    hits = (await client.request("search_knowledge_base", query=query))["citations"]
    if not hits:
        degrade("no_evidence", dependency="search", action="draft")
record_outcome(state_dir, task, user, project, status="draft", elapsed=seconds)
details = stats(state_dir, task, user, project)
panel = dashboard(state_dir, user_id=user, project_id=project, window_seconds=3600)
```

- `deadline` 是 `time.monotonic()` 绝对时间，`max_cost` 是同一任务跨重启累计预算，两者可为空。线程间用 `asyncio.to_thread` 或 `ContextExecutor` 传递上下文。`current_scope()` 返回当前上下文或 None。
- `call(kind, provider, operation, fn, *, model="", estimated_cost=0, tokens=0, attempts=None, timeout=None, on_cancel=None, write_key=None, lookup=None, measure=None)` 支持 model、image、search、database 和 tool。工具若已封装受管的外部调用，外层请传 `attempts=1`。回调可用 `request_timeout(default)` 获取剩余时间。`on_cancel` 用于通知中止可取消操作。
- `GatewayError(code, retry_after=None)` 的 `code` 包括 cancelled、deadline、budget、uncertain_write、authentication、invalid_request、throttled、circuit_open、timeout、unavailable、invalid_response 和 forbidden。`retry_after` 单位秒。界面可显示 `str(exc)`。工具参数错误、越权、服务异常可直接抛出此异常进入同一诊断流程。
- `stats` 返回 cost、tokens、retries、attempts、degradations、events、trace_id、unpriced 等。费用数值为已知费用与保守预估的合计。unpriced 非零时总费用未知。每次尝试独立记录，包含重试。看板 `dashboard` 返回 success_rate、p95_ms、queue_length、throttles、circuits_opened、degradation_rate、alerts 等。比率范围为 0 到 1。

## 配置额度与费用

应用启动时读取 `.env` 和进程环境变量。修改后需重启。下表给出未覆盖时的本机联调值，部署时请用服务商配额和压测结果调低或调高。

| 依赖 | 供应商并发 / 用户并发 | 供应商 RPM / 用户 RPM | 单次请求超时 | 最多尝试 |
| --- | --- | --- | --- | --- |
| model | 4 / 2 | 120 / 60 | 240 秒 | 3 |
| image | 2 / 1 | 120 / 60 | 240 秒 | 3，结果未确认时禁止重发 |
| search | 4 / 2 | 180 / 90 | 16 秒 | 3 |
| database | 8 / 4 | 1200 / 600 | 5 秒 | 3，MCP 目录查询指定 1 次 |
| tool | 4 / 2 | 120 / 60 | 120 秒 | 1 |

- 按依赖种类和供应商分别保留额度。默认每分钟 200 万 Token，每用户 100 万 Token，按连续 60 秒滑动窗口计数。RPM 或 TPM 设为 0 可关闭对应限制。一个供应商最多排队 32 个请求，每用户最多 8 个，等待上限 10 秒。队列满或超出等待时间时，`GatewayError.retry_after` 给出下一次可尝试的秒数。不同供应商可独立工作。
- 最长执行时间取请求、上层调用、节点和任务的最小剩余时间。等待配额和退避时不占用调用名额。HTTP 连接和读超时同时受剩余时间约束。收到取消信号后调用 `on_cancel` 终止可中止的子进程。无法强制中断的同步 I/O 会保留独立名额至工作线程退出，防止后台请求越积越多。
- SDK 重试关闭。网关对断连、超时、429 和临时 5xx 最多追加两次尝试，默认从 0.5 秒开始指数退避并叠加上下 20% 抖动，优先使用服务端的 `Retry-After`。400、401、403 等永久性错误直接反馈。公开文献平台各自的最短请求间隔继续生效，arXiv 额外限制为单连接。项目内的有效公开文献缓存先于外部调用读取。
- 熔断键包括依赖种类、供应商、模型和接口。60 秒内完成至少 10 次尝试，且超时和临时服务故障合计达到 50% 时开启熔断。冷却 30 秒后，原子分配一次探测，成功清空旧窗口，失败重新冷却。429 触发供应商冷却，不计入熔断错误数。速率、排队、费用预留和熔断状态在同一根目录的工作进程间共享。
- `ORCHESTRA_LIMITS_JSON` 支持先按种类、再按 `种类/供应商` 覆盖。可配置字段见 `research_core/runtime/admission.py` 的 `Limits`。例如下列配置把模型并发限制为 2，单个用户限制为 1，并单独下调 OpenAlex 请求频率。

```dotenv
ORCHESTRA_LIMITS_JSON='{"model":{"concurrency":2,"user_concurrency":1,"queue":8,"user_queue":3,"timeout":90},"search/openalex":{"rpm":30,"user_rpm":15}}'
```

### 估价与备用模型

`ORCHESTRA_PRICES_JSON` 按精确模型名配置报价。文本模型的 `input` 和 `output` 单位为美元 / 百万 Token，`image` 为美元 / 张。下方是格式示例，价格仅用于演示，实际使用请按合同填写。设置任务费用上限后，未配置单价的付费调用会在发送前暂停。没有费用上限的任务允许价格未知，但 `unpriced` 大于 0 表示只能报告已知部分。人工配置的节点级成本预览与供应商价目表独立。

```dotenv
ORCHESTRA_PRICES_JSON='{"writer":{"input":1,"output":2,"image_tokens":8192},"image-model":{"image":0.02}}'
ORCHESTRA_MODEL_MAX_OUTPUT=8192
ORCHESTRA_FALLBACK_MODELS_JSON='{"user-a":{"project-a":{"writer":"writer-approved-backup"}}}'
```

每次尝试前按文本 UTF-8 字节数、消息头、每张输入图片的 `image_tokens` 预估量和最大输出 Token 预留额度。要求网关把输出上限一同发送给模型。服务商返回用量时按实际用量和配置单价重新计算，错误响应里的用量也计入。如果没有返回用量，保留保守估算并标记 `source=estimate`，若无单价则标记 `unknown`。估算会因分词、图像处理与计价策略产生偏差，不能代替供应商账单。费用预算是调用前的应用级控制。

默认没有备用模型。管理员需明确授权同一百炼端点下的用户、项目、主模型和备用模型组合。只有主模型超时、暂时不可用、限流、熔断或预算不足才尝试已授权的模型。备用路径同样经过请求准入、响应解析、事实核查和定稿检查。参数、认证和权限错误不会切换模型。

### 写入结果不明时

1. `call(..., write_key=..., lookup=...)` 用用户、项目、任务、节点、输入版本、目标接口及业务键生成回执编号。首次调用前登记待写状态，成功后先原子保存私有 JSON 产物，再记录其校验值。绘图按图 ID 和修改轮次复用回执，避免重启后因生成提示词不同而重复下单。
2. 写入超时或中断时先核对本地产物。进程在落盘后、标记成功前退出时，任务详情通过 `recover_local_writes` 恢复校验通过的回执，保留运行中写入的状态。若提供了无参 `lookup`，网关可通过受管的只读调用查询已执行结果。查不到结果时暂停重发，保留待核对回执。当前同步绘图接口无法从一个丢失响应的请求中取得供应商任务 ID，需人工核实。只有明确被拒绝的请求（如 429）可按普通规则重新尝试。
3. 从任务详情的 `pending_writes` 核对目标、模型、操作、时间和回执编号。供应商确认未执行后调用 `resolve_write(root, task_id, user_id, project_id, receipt, not_executed=True)`。若确认已执行，传入 `result=已核实的结果`，例如标准 PNG 的 Base64 内容。仅可处理当前任务已停止的未决写入，处理后续跑。原始回执属于研究产物，保存在私有状态目录，不进入追踪数据。

## Langfuse 与看板

本地统计不依赖 Langfuse。远程追踪默认为关闭，示例均使用占位值。服务名与追踪名称统一为 `paperpilot`。保留 `LANGFUSE_BASE_URL` 和 `LANGFUSE_SECRET_KEY`，再按部署的认证协议配置一项身份字段。要强制关闭远程追踪，设置 `LANGFUSE_TRACING_ENABLED=false`。

| 身份变量 | 认证方式 | 适用配置 |
| --- | --- | --- |
| `LANGFUSE_PROJECT_ID` | Bearer 密钥、`langfuse-project-id` 和 `x-langfuse-ingestion-version: 4` | 当前 [Langfuse OTLP 指南](https://langfuse.com/integrations/native/opentelemetry) 中的 v4 接入方式。两个身份字段均存在时优先 |
| `LANGFUSE_PUBLIC_KEY` | HTTP Basic，编码 public key 和 secret key | 采用 Basic 的兼容部署，需支持 OTLP（自托管 v3.22.0 起提供），见[官方 Basic 导出示例](https://langfuse.com/integrations/frameworks/google-adk-java) |

```dotenv
LANGFUSE_BASE_URL=https://your-langfuse.example
LANGFUSE_PROJECT_ID=your-project-id
LANGFUSE_SECRET_KEY=your-secret
```

- 导出器只向上述主机的 `/api/public/otel/v1/traces` 发送 OTLP HTTP/JSON。远程主机要求 HTTPS，本机回环地址允许 HTTP。禁止重定向。每次执行的工作流、Agent 节点、MCP 工具和实际请求以父子 Span 关联。任务对外使用与用户及项目绑定的 `trace_id`，同一逻辑调用的重试共享 `call_id`。以任务详情中的 `trace_id` 查询即可定位每次尝试、HTTP 错误码、延迟、Token、估价来源和降级路径。
- 只导出明确列入白名单的机器标签和数字，不上传提示词、研究材料、响应正文、原始异常、业务密钥或用户身份。接入新工具时，`provider`、`operation`、`model` 与降级原因应传固定机器标识。含 URL、密钥特征或自定义章节标题的字段会散列。检查点、论文和私有写入回执仍含原始工作材料，请限制状态目录权限。
- 任务状态落盘后才异步导出，队列上限为 16 个批次。连接超时 0.5 秒，读取超时 1 秒。导出错误和队列拥塞仅影响远端副本。看板 `trace_export` 和告警区分鉴权失败、配置错误、部分拒绝与服务不可用。可在短生命周期程序退出前调用 `flush_traces()` 等待有界时间，再读取 `stats` 查询导出结果。
- 看板默认使用最近一小时每个任务的最新结果，分母包括完成、降级草稿、失败和过期。只有 `completed` 计入成功。P95 累加同一任务各轮已记录的活跃时长，排除审批等待，另提供请求级 P95。降级率包括降级草稿及窗口内曾经降级的终态任务。连续三次依赖异常或连续三个已结束任务未定稿时告警。查询指定用户和项目时只返回其范围内的统计。

## 本地验收

在项目目录运行以下命令。首条使用内存模拟接收器，第二条通过仅限 `127.0.0.1` 的临时 HTTP 端口再校验一次追踪协议与模型 SDK 的实际请求次数。均使用模拟密钥和合成数据，不访问真实百炼、论文服务或 Langfuse 实例。

```bash
python -m unittest discover -s tests -p 'test_reliability*.py' -v
PO_TEST_LOOPBACK=1 python -m unittest discover -s tests -p 'test_reliability_adapters.py' -v
```

故障覆盖包括并发和有界队列、RPM/TPM 与其他用户隔离、429、连续 503 与 401、预算竞争、进程退出后的未决写入、熔断探测互斥与恢复、授权备用模型、受控缓存复用、逐次计费、数据脱敏和追踪中断。降级草稿、选择性补做与最终编译由工作流和项目集成测试共同验证。
