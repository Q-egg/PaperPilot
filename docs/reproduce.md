# 复现 PaperPilot

演示使用合成文献、实验记录和固定模型输出。首次安装需要联网下载依赖、容器和本地向量模型。启动后可以在没有外部模型密钥的情况下验证编排、证据核验、局部修订、任务恢复和 PDF 交付。

## 先跑通一个完整任务

准备 Python 3.11 和 Docker Compose v2.24 或更新版本。在 macOS、Linux 或 WSL 的仓库根目录运行。没有 `python3.11` 命令时，脚本会尝试 `python3`，也可用 `PYTHON` 指向希望使用的解释器。

```bash
bash scripts/demo.sh --check
```

脚本准备 `paper/` 虚拟环境、`.paper.env` 随机凭据和 `.models/e5/` 模型文件，启动服务，再使用独立测试身份创建合成任务。预期输出为 `{"pass": 33, "fail": 0, "blocked": 0}`，报告存放在 `local-results/` 的独立子目录。检查内容包括四个审批点、任务续跑、事件重连、跨项目隔离和下载 PDF。

```bash
bash scripts/demo.sh
```

在打开的工作台里点击「运行演示任务」。[演示数据](../server/demo.py)中，Router 准确率的日志原值为 91%，初稿为 97%。打开任务详情，查看实验章节的修订和复审，下载 PDF 并检查结果是否恢复为 91%。

- 默认仅监听本机 18080 端口。端口冲突时，先运行 `python3 scripts/create_service_env.py`，将 `.paper.env` 中的 `PAPER_HTTP_PORT` 改为空闲端口，再运行启动脚本。
- 首次下载失败时可原样重跑。已通过校验的模型会被复用。已有部署应保留原有凭据与数据卷。
- 运行 `docker compose --env-file .paper.env ps` 查看状态。停止时用 `docker compose --env-file .paper.env down` 保留数据卷。更多选项见[部署与接口](service.md)。

## 离线回归和 Agent 评测

完整本机回归需要 Python 3.11、项目依赖、中文字体和包含 XeLaTeX、pdfLaTeX、BibTeX 的 TeX 发行版。纯容器演示不要求宿主机安装 TeX。以下命令在仓库根目录执行。

```bash
paper/bin/python -m pip install -r requirements.txt
run_id="$(date +%Y%m%d%H%M%S)"
out="local-results/$run_id"
paper/bin/python -B -m benchmarks.verify --loopback --output "$out/tests"
paper/bin/python -B -m benchmarks.agent_eval --output "$out/agents"
paper/bin/python -B -m benchmarks.skill_eval --output "$out/skills.json"
paper/bin/python -B -m benchmarks.run --repeats 1 --output "$out/workflow"
```

- `tests/tests.json` 应显示 220 项通过，零跳过。`--loopback` 只启用本地 HTTP 模拟服务。[六章纠错用例](../tests/integration/test_paperpilot.py#L123)还检查了另外四章未被改写。
- `agents/summary.json` 汇总本轮规则识别、记忆与本地检索结果。评测器在独立进程和临时目录内运行。
- `agents/replay_*.json` 使用[冻结的合成测试输入和盲评标注](../benchmarks/fixtures/replay/)复算历史得分。发布前已清空追踪 ID。模型与规则兜底首轮为 59/60，规则为 49/60。重放不会调用外部模型，也不代表重新推理的结果。

- `skills.json` 对比空技能库、仅按 Agent 和工具权限加载、按完整场景加载。使用相同的六章英文样例、固定模型响应和真实工作流。记录技能指令字节数、模拟输入 Token、模型调用和 MCP 工具执行次数，无法衡量线上模型的成稿质量。
- `workflow/comparison.md` 对比同一套工作流的串行和并发模式。8 个场景覆盖自带配图、自动绘图、缺材料、错引、错数、缺乏依据、依赖不可用和中断续跑。

## 检索、并发和中断恢复

先完成启动和依赖安装。每次使用新的测试项目名，防止上次写入的文献影响召回。留出集脚本会把合成材料渲染成单页 PDF 再上传。

```bash
run_id="$(date +%Y%m%d%H%M%S)"
out="local-results/$run_id"
paper/bin/python -B scripts/bench_local.py holdout --project "holdout-$run_id" --output "$out/holdout.json"
paper/bin/python -B scripts/bench_local.py load --project "load-$run_id" --output "$out/load.json"
docker compose --env-file .paper.env run --rm --no-deps -T -e PAPER_ALLOW_LIVE=0 --entrypoint python api -B - < benchmarks/service_eval/faults.py
```

[留出集](../benchmarks/service_eval/holdout.json)包含 32 篇独立编写的合成短文和 48 道中英文题目。每题只标一个相关文档。查看 `results.hybrid.summary.all` 下的 `recall@1`、`recall@3`、`recall@5`，本机分别命中 35、45、48 题。跨语言首位命中 11/24。真实论文库的长度、语种和规模会影响结果。

负载脚本检查同一任务 ID 的 8 路并发提交与状态查询。故障脚本只终止自己创建的测试子进程。若恢复成功，`recovery` 中的 `search_attempts` 为 1，`plot_attempts` 为 2，`pdf_created` 为真。实际耗时取决于机器、缓存与租约到期时间。

## 可选的真实模型评测

按[服务文档](service.md)配置自己的模型凭据。只有明确接受将合成测试请求发送到模型服务及其费用时，才使用以下命令。

```bash
paper/bin/python -B -m benchmarks.agent_eval --live --output "local-results/live-$(date +%Y%m%d%H%M%S)"
```

真实模型结果会随版本和供应商限流而变化。运行中生成的论文、检索响应、评测日志和访问凭据均应留在本机。
