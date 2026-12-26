# PaperPilot 命令行

以下命令在仓库根目录、已安装项目依赖的 Python 3.11 环境中运行。使用 `python -m research_core --help` 查看主命令，用 `python -m research_core edit --help` 查看某一命令的参数。

**模型调用范围**　`run`、`resume` 及执行写作或绘图的 `dispatch` 可能把研究材料、项目上下文及相关证据发送给配置的模型服务，可能计费。`assist` 默认发起意图识别和提示词改写，附加 `--local` 可完全离线预览。会话管理与执行示例见[科研助手](assistant.md)。配置 `--online-search` 后还会将学术检索词、文献题名或标识发送给线上检索服务。请确认材料有使用授权。外部模型、单价与追踪配置见[可靠性说明](reliability.md)。验收命令 `python -m unittest discover -s tests -p 'test_research_core_cli.py' -v` 使用离线服务替身，无需提供真实密钥。

## 1 准备材料和任务

`--root` 默认读 `ORCHESTRA_ROOT`，未设置时使用项目内的 `.orchestra/`。`--user` 默认读 `ORCHESTRA_USER`，缺省为 `local`。`--project` 缺省为 `default`。这些参数和 `--json` 可以放在主命令前或后。命令行指定值优先。用户和项目 ID 是本地数据隔离标识，不承担登录验证。保管好状态目录，其中含未发表材料和原稿。

材料目录使用原有的 `idea_sparse.md` 和 `experimental_log.md`。自带配图时，在 `figures/info.json` 写入相对于 `figures/` 的文件名及图注。可选 `papers/` 内的每个 PDF 自动建索引，同名 JSON 文件可提供标题、作者和年份等元数据。

```text
materials/
  idea_sparse.md
  experimental_log.md
  figures/
    info.json
    accuracy.png
  papers/
    Lin2024.pdf
    Lin2024.json
```

```json
[{"name": "accuracy.png", "caption": "验证集准确率"}]
```

以下示例使用固定任务 ID。实际使用时换成自己的任务名和材料路径。设置 `plan` 审批点后，材料齐全时会停在研究计划审批，尚未请求模型。

```bash
python -m research_core run study-01 ./materials --language zh --template cvpr2025 \
  --approvals plan,outline,evidence,final --max-rounds 3 \
  --timeout 3600 --node-timeout 600 --concurrency 4 --per-user 2 --cache-ttl 86400
python -m research_core tasks
python -m research_core status study-01 --view plan
python -m research_core approve study-01 --version 1 --note '核准研究目标与材料'
python -m research_core resume study-01
```

- 新任务使用 `run TASK MATERIALS`。同一用户和项目下，已存在的任务请使用 `resume TASK`。首次配置会保存，重启后仍有效。续跑将检查输入、产物、本地文献和长期记忆版本。
- `--language zh|en` 选择论文语言，`--template cvpr2025|iclr2025` 选择会议模板。无图时默认自动绘图。传 `--no-plot` 可关闭自动绘图，缺图会保留待补草稿。已有图片时直接复用。
- `--cutoff YYYY-MM` 限制在线文献的发表月份，`--critic-rounds N` 设置单图检查轮数。`--model` 和 `--image-model` 指定配置服务上的模型。
- `--approvals` 用英文逗号分隔希望人工把关的环节，未指定时不设固定审批点。事实核查、证据缺口和预算上限仍会阻止定稿。
- `--timeout` 是任务累计执行时长上限，`--node-timeout` 是节点时限，`--cache-ttl` 为结果缓存有效期，单位均为秒。缓存时间为 0 时仍可恢复同一任务的断点。`--expires-at` 另设不可逾越的 Unix 时间戳。并发配置建议各工作进程一致，串行评测时将 `--concurrency` 设为 1。
- `--max-cost` 设置任务总费用上限，单位 USD，配置上限时需提供模型单价。`--estimate write=0.02 --estimate review=0.01` 演示如何给节点设置单次预算估值，示例数字仅演示语法，不代表服务商报价。系统在准入和变更预览时使用估值。预览会单列缺少估价的节点，未计价部分不能视作免费。实际计费以服务商账单为准。
- `--prompt-limit write=64000` 为章节输入设置预算，支持 `outline, plot, write, review, revise`。受保护的数据超限时会暂停，使用 `edit TASK --prompt-limit write=新数值` 后再续跑。

## 2 预览和人工审批

```bash
python -m research_core status study-01
python -m research_core status study-01 --view outline
python -m research_core status study-01 --view skills --json
python -m research_core preview study-01 --section method '说明路由机制及模块边界'
python -m research_core edit study-01 --section method '说明路由机制及模块边界' --version 1
python -m research_core resume study-01
```

按 `status` 返回的当前审批点逐个核对。`plan` 对应 `--view plan`，`outline` 对应 `--view outline`，`evidence` 对应 `--view search`，`final` 对应 `--view write` 与 `--view review`。`--view approvals` 可查看审批记录和版本差异。以下是独立示例，按当前状态选择使用。

```bash
python -m research_core approve study-01 --note '已核准当前大纲'
python -m research_core reject study-01 --note '需要补充消融实验'
python -m research_core pause study-01 --note '等待新材料'
python -m research_core edit study-01 --log ./new-experiments.md
python -m research_core edit study-01 --manual method ./method.tex
python -m research_core edit study-01 --unprotect method
python -m research_core preview study-01 --figure ./accuracy.png '验证集准确率'
python -m research_core edit study-01 --figure ./accuracy.png '验证集准确率'
python -m research_core edit study-01 --patch ./changes.json
python -m research_core edit study-01 --approve-evidence APPROVAL_ID --note '已逐字核对原文与论点'
```

- `preview` 返回预计受影响的节点、需更新的产物、已知新增费用和版本号。提交时附带 `--version` 可阻止旧页面上的变更覆盖新版本。
- `edit`、`approve`、`reject`、`pause` 和 `resolve` 都不触发付费续跑。审批后执行 `resume`。驳回后先 `edit` 再 `resume`。单独使用 `cancel TASK` 会终止该任务，取消后无法续跑。
- `--manual` 保护手工正文，参数为章节 ID 与 UTF-8 LaTeX 片段文件。该章节仍要核查。多张图片用多个 `--figure 路径 图注`，这会替换全部自带配图。使用 `--clear-figures` 删除任务对自带配图的引用。
- 先用 `status TASK --view review` 查看待复核的论点、原文、页码与 `approval_id`。只有已核对、确有原文支持的论点才应传给 `--approve-evidence`。缺少 PDF 原文时请先导入。标识与原文和论点绑定，内容改变后需要重新核查。
- `--patch` 接受 UTF-8 JSON 对象。可局部调整 `sections`、`manual`，也可传完整 `outline`、`constraints`、`online_search`、`cutoff`、`image_model`、`critic_rounds` 或 `prompt_limits` 等字段。章节 ID 使用原大纲里的键。

```json
{
  "sections": {"experiments": "按数据集拆分结果，报告样本量"},
  "constraints": ["保留负面结果"],
  "prompt_limits": {"write": 64000, "review": 128000}
}
```

## 3 文献与长期记忆

```bash
python -m research_core index ./Lin2024.pdf --doc-id Lin2024 --title 'Sparse routing' --year 2024 --author 'A. Lin'
python -m research_core library
python -m research_core library --query 'sparse routing' --rounds 1 --limit 5
python -m research_core memory add '只使用验证集调参' --key scope --source protocol.md --source-version v1
python -m research_core memory list --all
python -m research_core memory search '验证集'
python -m research_core memory correct scope '保留固定测试集' --source protocol.md --source-version v2 --version 1
python -m research_core memory invalidate protocol.md v3
python -m research_core memory delete scope --version 3
```

`index` 以文献 ID 更新索引，重导同一 PDF 可复用版本。可用 `--doi`、`--venue` 和多个 `--author` 补充元数据。记忆的 `--source-version` 表示原始材料版本，`--version` 表示记忆条目版本。`invalidate` 会使来源版本不符的记录失效，`list --all` 可查看。更多规则见[质量控制说明](quality.md)。

## 4 追踪、核对与输出

```bash
python -m research_core trace study-01
python -m research_core dashboard --window 3600
python -m research_core status study-01 --json
```

如果回执未确认，先查看 `trace` 中的 `pending_writes`，再向供应商核对。以下两条命令只执行符合已核实结果的一条。确实未执行时使用第一条，已取回生成结果时使用第二条。无法确认时保留暂停状态，避免重复计费。

```bash
python -m research_core resolve study-01 RECEIPT --not-executed
python -m research_core resolve study-01 RECEIPT --image ./recovered.png
```

默认文本输出包含任务状态、缺口、用量和交付报告本地路径。机器可读模式 `--json` 的标准输出为单个 JSON 对象，其他进度消息写入标准错误。完整状态可能含原始材料，避免直接发送到外部日志。管理操作成功返回 0。运行和续跑定稿或等待正常审批返回 0，工作流失败返回 1，输入或配置错误返回 2，草稿、暂停、驳回、取消及过期返回 3。
