# PaperPilot 服务版使用说明

## 从工作台开始

在 PyCharm 打开包含 `compose.yaml` 的目录，选用 Python 3.11，直接运行根目录的 [app.py](../app.py)。终端中可用 `python app.py`，macOS 也可双击[打开科研工作台.command](../打开科研工作台.command)。macOS 上若 Docker 尚未就绪，启动器会尝试启动 Docker Desktop。Linux 或 WSL 上请先启动 Docker。

启动器会复用已有凭据，检查检索模型文件并启动容器。服务就绪后，默认浏览器会自动登录并打开科研助手。启动器使用 `.paper.env` 中的凭据申请一次性票据，票据有效期为 60 秒。打开页面后，工作台会从地址栏清除票据，将其兑换为有效期 4 小时的浏览器会话。运行窗口正常退出后，服务会继续在 Docker 中运行。

在同一浏览器配置中刷新或重新打开[工作台](http://127.0.0.1:18080/)，可以复用当前登录状态。退出登录会同时结束该工作台其他标签页的会话。若会话过期、已退出或浏览器未自动打开，请确认默认浏览器可用，再运行 `app.py`。服务仍在运行时，执行 `paper/bin/python scripts/launch.py` 也能重新自动登录。请勿分享票据、会话或令牌。

1. 点击「运行演示任务」。演示只使用合成文献和固定模型输出，实际执行 LangGraph、MCP、数据库访问、绘图、核查和 PDF 编译。演示文献与用户的论文库隔离。
2. 在侧栏切换到自己的项目，在「论文库」上传带文字层的 PDF，等待向量索引完成。使用中文或英文提问，选择检索方式并回看页码。重复使用同一文献标识会更新该文献。
3. 在「长期记忆」记录明确的写作约束，填写来源、版本及可选失效时间。会话记录与长期记忆分开管理。
4. 在「科研助手」输入需求。默认使用本地规则和模板。勾选「调用模型改写」后确认发送，意图和改写由两个独立 Agent 处理。意图不明确时在同一会话补充。
5. 全文任务可带入「新建任务」，选定实验记录、配图、语言、模板、在线检索权限与审批点。真实任务需要配置模型密钥并确认费用。「任务与审批」展示节点、工具调用和结果文件，可暂停、续跑、修改、批准、驳回或取消。
6. 引文核验失败时查看原句与来源。可展开「手工修正正文」，只替换受影响的章节，保存后续跑。修订要求和手写正文有不同含义，手工保护期间禁止自动覆盖该章。只有确认原文支持时才核准证据。

## 部署与进程

从仓库中包含 `compose.yaml` 的目录执行。需要 Docker Compose v2.24 或更新版本、Python 3.11 和网络可用的首次构建环境。已有的 `paper` 是虚拟环境目录，也恰好与 MySQL 库同名，二者独立。

本机与容器共用 [requirements.txt](../requirements.txt) 和其中引用的[服务依赖](../requirements-service.txt)。镜像从 [deploy/runtime.txt](../deploy/runtime.txt) 安装，在共用清单上应用[容器版本约束](../deploy/constraints.txt)。新增直接依赖只需在共用清单中声明一次。

```bash
# 仅在没有本机虚拟环境时初始化
python3.11 -m venv paper
paper/bin/python -m pip install -r deploy/launcher.txt

# 下面两个准备命令可重复执行
paper/bin/python scripts/create_service_env.py
paper/bin/python scripts/fetch_embeddings.py
docker compose --env-file .paper.env up -d --build --wait --wait-timeout 150
docker compose --env-file .paper.env ps
paper/bin/python scripts/launch.py
```

端口冲突时，在首次启动前修改 `.paper.env` 中的 `PAPER_HTTP_PORT`，之后重新运行 Compose 和启动脚本。

模型脚本只获取固定的分词器与量化 ONNX 文件，按 SHA-256 校验。合计约 135 MB，保存在 `.models/e5`。检索时使用本地 CPU，按[多语言 E5 模型卡](https://huggingface.co/intfloat/multilingual-e5-small)的查询与文段前缀、掩码平均池化和归一化方法生成 384 维向量。权重采用[量化 ONNX 版本](https://huggingface.co/Xenova/multilingual-e5-small/tree/main/onnx)。模型以只读目录挂载，未打进镜像。实际语料不会被发给嵌入服务。

| 容器 | 职责 | 持久化 |
|---|---|---|
| api | FastAPI、浏览器客户端、任务受理、SSE、队列补投、索引补偿 | 只绑定 127.0.0.1，默认 18080 |
| worker | Celery 两个并行执行进程、LangGraph、MCP、审稿和编译 | 与 API 共用 state 卷 |
| mysql | MySQL 8.4，固定库 paper。存放任务、检查点、事件、长期记忆、文献及调用日志 | mysql 卷 |
| redis | 逻辑库 0 为 Celery broker，逻辑库 1 为短期会话、临时登录和文献搜索缓存 | redis 卷，启用 AOF |
| chroma | 按用户和项目区分向量集合，保存证据标识、向量和定位元数据 | chroma 卷 |

配置来自 [.env.example](../.env.example) 所示的模型变量，以及自动生成的 `.paper.env`。前者用于模型和第三方服务，后者保存本部署的数据库密码、访问令牌和 HTTP 端口。保留原有密钥文件，使用已有卷时不要重新生成数据库密码。将 `PAPER_ALLOW_LIVE=0` 可关停真实推理。验证身份 `verification` 仅可调用本地演示及离线接口。个人令牌映射到 local，其他身份由 `PAPER_EXTRA_USERS` 配置。修改配置后重新执行 Compose 的 up 命令。

容器已按单机共享卷模式部署，任务产物、调用回执、并发名额和文件锁需要同一个文件系统。部署到多主机之前需另外设计共享存储和锁。默认登录适合个人开发机，未做公网部署。备份时同时保留数据库、state 卷和凭据，Chroma 向量可从 MySQL 已保存的原文片段重建。服务版不自动导入独立 CLI 或旧工作台的本地数据目录。

## 接口约定

访问[本机 OpenAPI](http://127.0.0.1:18080/docs)查看完整字段。脚本客户端使用 `Authorization: Bearer <token>`。工作台通过同源请求、`X-PaperPilot-Client: workbench` 请求头和 HttpOnly 会话 Cookie 完成认证。两者都可通过 `X-Project` 指定项目，默认为 default，非 ASCII 名称使用 URL 百分号编码。调用者不能提交任意 SQL、执行器名称或服务器文件路径。

| 方法和路径 | 行为 |
|---|---|
| GET /health/live、GET /health/ready | 进程存活及 MySQL、Redis、Chroma 检查。Worker 另有容器健康检查。 |
| POST /api/access、POST /api/connect | 启动器用长期令牌申请一次性票据，工作台用票据换取短期会话。 |
| GET /api/me、DELETE /api/access | 查询当前身份和项目，或结束当前会话。 |
| POST /api/chat | 传 thread、text、use_model 等字段，返回识别结果、改写、澄清、降级原因、费用与会话版本。 |
| POST /api/chat/dispatch | 指定 thread 与 version，执行最近的有效预览。全文进入队列，修订暂存计划，检索和核查返回结果，独立绘图需确认模型费用。 |
| GET、DELETE /api/sessions/{thread} | 查看或清空当前会话。短期记忆保留最近 8 轮，24 小时无新写入后过期。 |
| GET、POST /api/memory，PATCH、DELETE /api/memory/{key} | 项目长期记忆。修改和删除要求匹配 version。 |
| POST /api/knowledge/upload | multipart 文件 file、文献标识 doc_id、可选 title、year、author、doi。单个文件最大 25 MiB。 |
| GET、DELETE /api/knowledge | 查看论文与索引状态，或按 doc_id 删除。 |
| POST /api/knowledge/search | 传 query、limit 和 mode。lexical 使用 BM25 与字符 TF-IDF，dense 使用 E5 和 Chroma，hybrid 融合两路。返回实际 mode 与 degraded。 |
| POST /api/knowledge/rebuild | 重新安排当前项目全部文献的向量同步。 |
| POST /api/figures/upload | 保存已校验的图片或 PDF，返回当前项目可用的资源标识。 |
| POST、GET /api/tasks | 创建任务或查看最近 200 个任务。相同 task_id 和内容重放返回 200，首次受理 202，冲突 409。未给 task_id 时可提供 Idempotency-Key。 |
| GET /api/tasks/{id}、/result、/trace、/files/{name} | 状态与节点、正文和证据、调用轨迹、校验过的产物。 |
| GET /api/tasks/{id}/stream | 按事件 ID 推送状态、节点、调用、工具、章节预览与交付文件。重连时携带 Last-Event-ID。 |
| POST /api/tasks/{id}/approve、reject、pause、resume、cancel、edit | 携带 version 和可选 expected_epoch 防止旧操作覆盖新计划。批准会重新入队，修改后暂停。 |
| POST /api/tasks/{id}/resolve | 仅当向供应商确认写入未执行时，提交对应回执和 confirmed_not_executed。 |
| GET /api/dashboard | 当前用户和项目最近一小时的任务成功率、调用、限流、降级和耗时。 |

## 首次升级

首次启动时，API 为已有任务表增加从检查点派生的 `run_epoch` 列，并为旧文献补齐语言样本索引。首次迁移可能需要额外时间和磁盘空间，尤其是已有大任务表时。建议在空闲时升级，保留数据库、数据卷和凭据。已有检查点仍能读取。

## 恢复与降级

MySQL 中一次事务提交任务和排队事件。中继程序读取到期记录并发布消息，消息只包含内部任务标识与代次。Worker 通过条件更新领取执行权，每 15 秒续租一次，默认租约 45 秒。异常终止后重新调度，旧 Worker 的提交会被拒绝。连续中断超过上限会暂停，防止无限重复。一次请求去重和外部付费操作的幂等分别处理，结果不确定的外部写入仍需核实。

中继每批最多投递 32 条消息。单条投递失败不会中断后续消息，失败项在约 2 秒后重试。如果数据库也暂不可用，原 20 秒预留期到期后再试。新节点成功、人工恢复或通过审批会清零连续中断计数，复用旧检查点不会清零。连续失联第三次时暂停，等待人工恢复。

工作流使用运行序号和租约持有者判断是否已被接管，轮询无需反序列化整篇文稿。服务端检查点只保留最近 100 条内部事件，SSE 继续从独立事件表按游标读取。读取任务列表、记忆和文献不构建写作工作流。内置技能文件及参考材料按安装版本复用，调用时仍按实际场景和工具权限重新筛选。

上传文献后，原文和索引待办一起提交。按同页同节合并短行，检索时对中英文候选分别召回，语料充分时估计项目内语言中心，再按相关性和词项覆盖率融合。纯向量模式从文献语言样本和 Chroma 取候选，再按项目及当前证据 ID 在 MySQL 回查正文。混合与词项模式在同一进程内按项目和文献版本复用索引，最多保留 8 个项目、合计 32,000 个片段。公开检索接口同一篇论文只占一个排名。Chroma 不可用时，混合检索回退到词项检索，纯向量请求显式报错。后台检查待办并重试。每次取回向量后回查 MySQL 的当前证据标识。重建向量可在论文库页面发起。

```bash
# 日常检查和暂停，数据卷保留
docker compose --env-file .paper.env logs --tail=60 api worker
docker compose --env-file .paper.env stop
```

独立评测、接口验收和故障注入的运行方法见[复现说明](reproduce.md)。
