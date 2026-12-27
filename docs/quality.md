# 本地证据、上下文与事实核查

三个模块都可直接导入，方法是同步调用，输入输出均可用 JSON 表示。将服务端认证后的用户和项目 ID 传给构造器，两个类可共用同一数据目录。数据库按用户和项目组合隔离，原始 ID 不参与路径拼接。索引、审稿和提示上下文含研究材料，仅应存放在项目的私有目录，禁止作为遥测事件上传。

## 05 建立论文库并核对论点

```python
from research_core.rag.evidence_library import EvidenceLibrary

library = EvidenceLibrary(root, user, project)
metadata = library.index_pdf("paper.pdf", doc_id="Li2024", title="Sparse routing",
                             authors=["Y. Li"], year=2024, doi="10.1234/paper")
hits = library.search("sparse routing accuracy", limit=5, rounds=1)
citations = library.citation_map("sparse routing accuracy", limit=5, rounds=1)
sections = {"Related work": r"Sparse routing reached 92\% accuracy \cite{Li2024}."}
audit = library.audit(sections, citations)
```

- `index_pdf(path, doc_id=None, title=None, *, authors=None, year=None, doi=None, venue=None)` 索引本地 PDF。优先用调用方提供的出版信息，缺省用 PDF 的标题和作者元数据，题名缺失时回退到文献标识或文件名，不把文件生成日期当作发表年份。可指定正文里的引用键作 `doc_id`。未填写元数据时作者列表可为空，年份可为 `None`。若标识符不适合作为 BibTeX 键，则根据文献标识生成稳定的安全键。
- `search(query, limit=5, *, rounds=0)` 返回相关片段。每条含 `doc_id, title, version, section, page, text, evidence_id, score`，页码从 1 开始。`rewrite(query)` 生成本地扩展查询，`rounds` 限制证据不足时追加的检索次数。无需外部嵌入服务。
- `citation_map(query, limit=5, *, rounds=0)` 按文献聚合，返回 `{引用键: {citation_key, doc_id, paper_id, title, authors, year, doi, venue, version, abstract, verification, evidence}}`，`evidence` 为上述片段列表。`verification="local_pdf"` 表示可读的本地原文，出版信息仍须核对。写 BibTeX 时跳过未知字段并转义特殊字符。
- `verify(claim, doc_id, *, evidence_id=None)` 返回 `{exists, supported, evidence, reason}`，分别表示可定位该文献、存在支持论点的片段、匹配片段或 `None`、判定原因。可绑定一个具体片段，过期或不属于这篇论文的证据不会通过。
- `audit(sections, citations, *, approvals=())` 逐条核查正文引用，返回 `[{section, paragraph, claim, cite_key, doc_id, exists, supported, reason, evidence, approval_id}]`。若提供 `citations` 字典，仅使用其中登记的引用，文献标识优先取 `doc_id`。远程元数据和摘要不能代替 PDF 片段。
- 只对已人工核准的片段把 `approval_id` 加入 `approvals`。此标识是内容指纹，不是鉴权凭证。调用方应从审批记录取值，不能直接采信模型返回的 ID。绑定用户、项目、章节、段落、论点、引用及原文版本，对缺失的原文无效。

## 06 查看、修正与删除记忆

```python
from research_core.memory import MemoryStore

memory = MemoryStore(root, user, project)
entry = memory.remember("只使用验证集选型", "experiment.md", source_version="v1")
active = memory.list()
memory.correct(entry["key"], "只使用验证集选择超参数", "researcher")
context = memory.context("write", shared={"constraints": ["保留负面结果"]},
                         private={"notes": "本节只讨论准确率"},
                         history=[{"role": "user", "content": "批大小为 64。"}],
                         budget=4096)
memory.delete(entry["key"])
```

- `remember(text, source, *, key=None, expires_at=None, source_version=None)` 写入长期记忆，`expires_at` 使用 Unix 秒数，来源版本变化后可调用 `invalidate(source, source_version)` 失效旧值。用 `list(include_inactive=True)` 审查已过期及失效条目。修正按键递增版本，删除不保留条目正文。
- 写作节点使用 `write` 的预算。旧名称 `writer` 仍可用，显式传入的同名预算优先。
- `context(agent, *, shared=None, private=None, history=(), budget=None)` 只组合当前项目的有效记忆和本次传入的共享状态、该 Agent 私有状态、历史。私有上下文不写入长期记忆，不自动复用。历史支持字符串或带 `role/content` 的消息。预算按节点分配，也可传入正整数覆盖。返回 `{text, tokens, budget, dropped, ...}`。保留实验数字、证据 ID、约束和审批结论，优先压缩冗余历史。必要信息本身超出预算时抛出 `ContextOverflow(ValueError)`，应拆分输入或调整预算。

## 07 只修改出错段落

```python
from research_core.agents.fact_check_agent import FactCheckAgent

agent = FactCheckAgent(library, max_revisions=2, approvals=())
figures = [{"name": "accuracy.png", "caption": "Validation accuracy",
            "chart": {"labels": ["A", "B"],
                      "series": [{"name": "Accuracy", "values": [90, 92]}]}}]
log = "A accuracy: 90%\nB accuracy: 92%"
issues = agent.review(sections, log, citations=citations, figures=figures,
                      review={"issues": []})
result = agent.revise(sections, log, citations=citations, figures=figures,
                      issues=issues, round_no=0)
```

- `sections` 为 `{章节名: LaTeX 字符串}`，以空行分段。问题包含 `section, paragraph, type, evidence, suggestion`，段号从 1 起。审稿输入支持问题列表及 `{"issues": [...]}`，无可靠定位的意见交人工处理。
- `figures` 接受图表元数据列表，`chart` 可直接包含现有绘图器的 `labels` 和 `series`。比对图注和数值，缺少结构化数据时不推断像素对应的数值。
- 核查结构化图表时，将 `labels` 中的方法名与实验表第一列匹配，将 `series[].name` 与指标列匹配。行列分开保留，数字编号不会被丢掉。大小写、全半角和指标末尾的方向箭头会做规范化处理。匹配到单元格后优先核对单位和数值，不能用比较句或其他方法的分数替代。找不到行列对应关系时才回退到原有的文本匹配。
- 同一行列上的重复记录若数值一致，可正常通过。若同单位数值冲突或无法区分多个单位，返回 `ambiguous_cell`，不推测正确值。核查发现图表冲突时，任务暂停，报告列出需复核的方法和指标。含结构化图表的旧任务在续跑时会按新规则重核。
- `revise(..., rewrite=None)` 仅处理被定位的问题，保留 `previous`，返回 `{sections, previous, issues, changed, status}`。可选的同步回调签名为 `rewrite(section, paragraph, text, issues) -> str`，只返回该段新文本，外层负责模型调用限额。每轮重新核验正文、摘要、结论和交叉引用。`status` 为 `verified`、`needs_revision` 或 `needs_human`，`round_no` 从 0 开始，超过轮数禁止改写。调用方应将每轮结果及原稿一并交给工作流保存。

## 真实样稿中常见的五类问题

- **引文与解释。** 一条引文对应一条可定位的来源。中性引述可以匹配引号内的原句。多个引号分别绑定其后紧邻的引用键。即使原句匹配，只要外围还包含独立判断或否定，整句仍须修订或人工核对。原文、版本、登记及审批条件仍然有效。
- **图表引用。** 写作和修订节点使用程序分配的标签，例如 `fig:auto0`。排版时可将唯一的 `fig:图表标识` 别名解析到实际标签。未知和歧义标识继续报错。
- **派生统计。** 算术平均数和中位数需要从同一系列的已核对原始记录重新计算。程序用日志原值计算十进制结果，同时按统计工具的浮点算法复算，避免误拒舍入差异。正文和图注中明确指向某张图的统计量只能由该图支持。工作台可查看公式、原始值和日志行。跨方法统计不能充当单项测量或多次试验估计。混合单位、歧义行列或未核实的计算仍需复核。
- **无效修订。** 确定性检查失败后整次修订没有改变正文，流程立即暂停。模型审稿提出的意见仍允许复查一次。若同一章节的内容和待修问题再次出现，停止继续改写，标记人工处理。
- **标题与范围。** 审稿会收到标题和作者约束。在日志中有两个明确方法时，生成的比较标题若不能对应方法名，会改为使用原名的中性标题。工作流可以检查明确的中英文整章句数范围、测量值仅放实验章、引文仅放相关工作等要求。句数按整章计算，只有明确的章节约束才触发整章压缩。未明确声明的语义关系仍须作者确认。

## 判定范围与复验

检索融合 BM25 和字符 n-gram 的 TF-IDF 稀疏向量余弦相似度，按两个检索结果的倒数排名、正文覆盖率和短语命中重新排序。向量在本机计算。第一次检索覆盖不足时，系统可在预算内扩展中英术语或调用构造器传入的 `rewriter(query)`。检索分数只负责候选排序。默认支持判定要求原文整句经格式规范化后与论点一致。改写、翻译和方向相反的论点都需要复核。跨语言无重叠时，系统仅从已登记的候选片段 ID 回查当前版原文，供审批人阅读。扫描版 PDF 需要先补充文字层。

上下文默认按 UTF-8 字节数保守估算，模型有本地分词器时可传 `token_counter(text)`。节点私有输入、审批和必需数字超预算时，任务会暂停。可以拆分材料后再提交。旧版审批不能直接放行发生变更的论点。

数值纠错优先匹配实验日志的标签、单位和表格列名，仅在可定位到唯一对应值时自动替换。错误引用须有唯一的已登记原文支持同一论点，才会自动换键。每次改写检查段落边界、数值与引用保留情况。可传入 `recheck(revised_sections)` 重新生成外部审稿意见，工作流会在下一轮独立核查。无法判定的语义问题交用户复核。

从项目目录运行离线测试。测试创建实际中英文 PDF，使用本地 SQLite、工作流和工具协议。完整服务的审批、事件续传和 PDF 下载可按[复现指南](reproduce.md)单独验证。测试替换外部模型与在线检索，禁止真实计费请求。

```bash
python -m unittest discover -s tests -p 'test_quality*.py' -v
python -m unittest discover -s tests -p 'test_chart_swaps.py' -v
python -m benchmarks.chart_swaps --output /tmp/paperpilot-check
python -m unittest discover -s tests -p 'test_service.py' -v
```
