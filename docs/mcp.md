# PaperPilot MCP 工具

由 `orchestra.tools.Tools` 绑定当前节点的身份、项目论文库和本次检索的只读目录。工作流使用 MCP Python SDK 的进程内会话，不监听公共端口。可使用相同的工具定义启动标准输入输出服务。只读服务不会根据工具参数切换身份、数据库或联网模式。

```bash
python -m orchestra.tools --root .orchestra --user local --project default --task demo-01 --agent review
```

使用本地可信启动配置设置身份。默认从该任务的检查点读取引用目录。独立服务只在项目本地库搜索，工作流启用公开学术检索后才可查询线上平台。只有服务端提供的学术公开关键词进入线上检索，基于正文改写的补检词保留在本地。

| 工具 | 调用节点 | MCP arguments 示例 | 返回内容 |
| --- | --- | --- | --- |
| `paper_search` | search、supplement | `{"request":{"query":"sparse routing","limit":5,"rounds":1}}` | 引用键、元数据和检索片段 |
| `analyze_experiment` | outline、plot、review | `{"request":{"values":[82,91]}}` | 个数、极值、均值、中位数和总体标准差 |
| `query_database` | write、supplement、review、revise | `{"request":{"cite_key":"Lin2024SparseRouting"}}` | 文献键、标题、文献 ID 和版本 |

- 只读目录使用 SQLite 的只读连接、`query_only` 和固定参数化查询。工具不接受任意 SQL、文件名、脚本或角色。编译节点无 MCP 权限。
- 分析子进程仅处理有限数值，最多 4096 个值、128 KiB 标准输入，临时目录为空，关闭附加文件描述符，CPU 限制 2 秒，默认墙钟限制 3 秒。Linux 使用 128 MiB 地址空间和数据段限制。macOS 不支持相同的地址空间上限，使用输入上限、固定计算任务及 128 MiB 峰值检查。结果越限或格式不符时拒收。
- MCP 返回 `ok`、`data`、`error`、`recovery`、`retry_after`。参数问题要求修正，越权直接拒绝，临时失效可转本地检索或草稿，超时根据当前节点进入暂停或降级。追踪记录工具、逻辑调用和尝试状态，不记录参数与返回正文。
- 运行 `python -m unittest discover -s tests -p 'test_mcp.py' -v` 可验证独立 stdio 服务、只读查询、分析进程、输入限制、权限、超时和恢复。
