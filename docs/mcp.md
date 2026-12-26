# PaperPilot MCP 工具

[服务端](../research_core/mcp/mcp_server.py) 的 `TOOLS` 是工具注册表。每项绑定请求模型和执行函数，进程内会话与 stdio 服务使用相同注册表。[客户端](../research_core/mcp/mcp_client.py) 通过 MCP 会话调用服务端。工作流不需要额外监听网络端口。

### 工具与授权

| 工具 | 允许使用的角色 | 请求示例 | 返回内容 |
| --- | --- | --- | --- |
| `search_knowledge_base` | search、supplement、assistant | `{"request":{"query":"sparse routing","limit":5,"rounds":1}}` | 当前项目的 PDF 原文证据。指定 `view="passages"` 可取片段列表。 |
| `search_papers` | 开启联网的 search | `{"request":{"query":"sparse routing","limit":5}}` | 学术平台返回的候选文献，标记为 `metadata_only`。 |
| `analyze_experiment` | outline、plot、review | `{"request":{"values":[82,91]}}` | 个数、极值、均值、中位数和总体标准差。 |
| `query_database` | write、supplement、review、revise | `{"request":{"cite_key":"Lin2024SparseRouting"}}` | 引用键、标题、文献 ID 和版本。 |

[角色权限](../research_core/mcp/permissions.py) 给出每个角色能使用的工具范围。运行时还要与调度器实际分配的工具取交集。编译节点没有 MCP 权限。Skill 可以声明依赖，但不能授予工具权限。请求中不能指定其他项目、身份、路径、任意 SQL 或网络开关。

### 本地证据与公开检索

- [本地检索](../research_core/mcp/tools/search_knowledge_base.py) 只查询当前项目的 PDF。CLI 使用本机索引，服务版可以融合 Chroma 的向量结果。
- [外部检索](../research_core/mcp/tools/search_papers.py) 仅在全文任务显式允许联网且大纲给出有效检索词时启用。服务端只接受该大纲的前四个有效关键词。首轮并发查询 arXiv、OpenAlex、DBLP，按需调用 Crossref 和 Semantic Scholar 补充或核对元数据。
- 大纲没有关键词时，用研究目标在本地检索。审稿后从正文派生的补检词也只在本地使用。外部平台不可用时保留已查到的本地证据，页面和追踪记录会显示降级原因。
- 目录查询使用项目绑定的 MySQL 查询函数或 SQLite 只读连接。实验分析子进程只处理有限数值，最多 4096 个、128 KiB 输入，CPU 限制 2 秒，默认墙钟时间上限 3 秒。Linux 对地址空间和数据段设 128 MiB 限制，macOS 检查进程峰值内存。

### 独立服务与验证

在仓库根目录运行。stdio 默认只访问本地数据。引用目录从任务检查点取得，也可以用 `--catalog` 指定该任务的检索产物。

```bash
python -m research_core.mcp.mcp_server --root .orchestra --user local --project default --task demo-01 --agent review
python -m unittest discover -s tests/mcp_tools -v
```

工具返回 `ok`、`data`、`error`、`recovery`、`retry_after`。参数问题要求修正，越权请求直接拒绝，工作流按失败原因选择暂停或降级。追踪记录工具名和调用状态，不记录参数和返回正文。
