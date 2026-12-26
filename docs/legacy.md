# 本地兼容入口与环境配置

下方为保留的原版写作流程。服务版工作台请按[部署说明](service.md)启动。旧版 `frontend/app.py` 左上角也可切换至 PaperPilot 工作台。旧版与新版的检索、图表策略、文件目录及定稿检查不同。

本地版使用百炼北京地域的 `deepseek-v4.1-flash-1214` 完成大纲、检索词生成、候选论文筛选、写作、看图、审稿和评测。架构图由 `qwen-image-2.1-turbo` 生成和编辑。实验图由 DeepSeek 提取结构化数值，再用 Matplotlib 绘制柱状图、折线图、散点图或雷达图。

### 1. 准备环境

从含 `paper_writing_cli.py` 的目录运行。已有 `paper` 虚拟环境时可以直接使用。新环境需要 Python 3.11、`requirements.txt` 中的包，以及包含 XeLaTeX、pdfLaTeX、BibTeX 和对应模板依赖的 TeX 发行版。

```bash
source paper/bin/activate
python --version
which xelatex pdflatex bibtex
```

### 2. 补全 .env

已有配置时请保留原文件。全新安装可以从 `.env.example` 创建 `.env`。修改密钥后重新启动 Streamlit，终端里已导出的同名环境变量优先。不要把密钥写入代码、命令行或版本库。

| 变量 | 如何填写 |
| --- | --- |
| `ALIYUN_API_KEY` | 填一把北京地域的百炼 API Key，DeepSeek 与千问共用。兼容 `DASHSCOPE_API_KEY` 和旧配置 `DEEPSEEK_API_KEY` |
| `OPENALEX_API_KEY` | [OpenAlex 免费密钥](https://help.openalex.org/api/authentication/)，可选，未填写时使用匿名额度。等待邮箱确认时，服务会暂用匿名请求 |
| `SEMANTIC_SCHOLAR_API_KEY` | [Semantic Scholar 密钥](https://www.semanticscholar.org/product/api)，可选。匿名限流时保留其他学术来源 |
| `LITERATURE_CACHE_TTL_HOURS` | 本地检索结果缓存小时数，默认 24，设置 0 停用结果缓存，仍执行限流 |
| `DEEPSEEK_BASE_URL` | `https://dashscope.aliyuncs.com/compatible-mode/v1`，供 [DeepSeek Chat Completions](https://help.aliyun.com/zh/model-studio/deepseek-api) 使用 |
| `QWEN_IMAGE_BASE_URL` | `https://dashscope.aliyuncs.com/api/v1`，供 [千问原生同步生图](https://help.aliyun.com/zh/model-studio/qwen-image-generation-and-editing-api-reference) 使用 |

两个模型名称可以通过 `DEEPSEEK_MODEL`、`QWEN_IMAGE_MODEL` 调整。其他地域要同步更新两个地址和百炼密钥，并确认目标模型已开放。邮箱通知可选，需额外配置 `SMTP_EMAIL` 和 `SMTP_PASSWORD`。

### 3. 启动网页或命令行

```bash
python -m streamlit run frontend/app.py
```

访问终端显示的本地地址，在左侧 **论文语言** 选择中文（默认）或英文。选项只影响本次生成的论文和图表，不改变界面语言。正文、图注和审稿意见使用所选语言，文献标题、作者、引用键和用户上传的配图保留原样。

中文稿按所选模板排版，适合阅读和修订。请根据目标会议的投稿语言要求选择英文稿。中文用 XeLaTeX 和 `fontspec`，需有宋体（Songti SC 或 SimSun）、Noto Serif/Sans CJK SC 或 Fandol 宋体。自动绘制中文统计图时还需系统安装的中文字体。下载后编译 `main.tex` 时应保留同目录的 `paper_zh.tex`。英文使用 pdfLaTeX。

已准备示例数据时，点击 **载入 CVPR 示例**。首次运行可以在 **自动绘图** 选择 **关闭** 复用示例图片，然后点击 **开始写作**。选择 **开启** 会根据大纲自动生成图表。网页输出位于项目上级的 `demo_logs/paperpilot_run_时间戳/`。

命令行示例使用本机的 CVPR 示例数据。请提前将数据放入下方命令指定的目录。仓库不附带本地数据集，另见 [PaperWritingBench](https://huggingface.co/datasets/yiwen-song/PaperWritingBench)。

```bash
./paper_writing_cli.sh
```

脚本无参数时启用绘图并生成中文稿。命令行参数 `--paper_language zh` 表示中文（默认），`--paper_language en` 表示英文。也可指定自己的材料目录，至少包含 `idea_sparse.md`、`experimental_log.md`。使用现成图片时提供 `figures/` 与 `figures/info.json`，内容示例为 `[{"name":"method.png","caption":"Overview"}]`。

```bash
python paper_writing_cli.py \
  --raw_materials_dir datasets/cvpr2025/papers/cvpr2025_0b62029e18/raw_materials \
  --latex_template_dir templates/cvpr2025 \
  --paper_language zh --use_plotting true --plotting_max_critic_rounds 0
```

默认输出到新的 `paper_output_时间戳/`。如指定 `--output_dir`，请使用单独的空目录，已有的同名生成产物可能被替换。默认绘图检查 1 轮，传 0 可关闭检查和重绘。图像生成和模型调用可能产生费用。学术检索可匿名运行，使用 OpenAlex 时注意账户的免费额度。

### 4. 免费文献检索与降级

默认可不填学术检索密钥。密钥仅发给对应平台。百炼模型仍需单独配置。
DeepSeek 生成公开学术检索词，程序并发查询 [arXiv](https://info.arxiv.org/help/api/user-manual.html)、[OpenAlex](https://help.openalex.org/api/) 与 [DBLP](https://dblp.org/faq/How+to+use+the+dblp+search+API.html)。若没有带作者和摘要的候选，使用 [Crossref](https://www.crossref.org/documentation/retrieve-metadata/rest-api/) 补查。模型只能从候选编号中选择文献。选中后根据 DOI 查询 Crossref，并用 Semantic Scholar 校验题名和补充引用信息。

- 先按 DOI、去版本的 arXiv ID 匹配，再按规范化标题、作者和年份去重。不同正式 DOI 不靠标题强行合并。跨章节保留检索词和来源。已有正式发表信息时优先使用，预印本保留 arXiv 标识。
- 每个来源有独立限流和冷却状态。arXiv 单连接、请求起点至少间隔 3.1 秒。HTTP 429 遵守 Retry-After。超时、无效响应或验证页只暂停对应来源，其他平台继续工作。不会通过切换密钥绕过限流。
- 在项目 `.cache/literature/` 下按平台保存 SQLite 缓存，可用 `LITERATURE_CACHE_DIR` 指定目录。相同检索请求跨线程、跨进程复用。有效空结果最多缓存 5 分钟，网络错误不缓存为检索结果。删除缓存前先停止所有任务。
- 需要接入新工具时，在 `utils/literature/providers.py` 中实现 `Provider.search`，返回 `Publication`。将来源注入 `FreePaperSearch(providers=...)`，也可以为 `HybridLiteratureAgent` 注入独立的 `search` 和 `resolver`。本地限流与缓存由 `utils/literature/transport.py` 统一处理。

### 5. 检查输出

- `outline.json` 保存写作计划。`plotting_results.json` 和 `figures/*.png` 保存自动绘图结果。人工核对图表数据和标注，数值存在性检查无法保证标签与数据逐项对应。
- `literature_agent_output/citation_map.json` 保存来源、查询词、标识符、作者、可用的 DOI、摘要和引用次数。缺失的引用量记录为 `null`。单一来源标记为 `single_source`，跨来源匹配标记为 `cross_checked`。元数据匹配不代表原文支持论文中的具体论断，请核对原文。
- 检索截止月份由 `--research_cutoff YYYY-MM` 指定，默认当前月，不含当月。若只知道年份且和截止年份相同，保守排除。所有来源都无法提供带作者和摘要的有效记录时，流程明确报错并停止，不编造文献。
- 最终文件为 `final_paper.pdf` 和 `content_refinement_workdir/final_refined_paper.tex`。完整运行会把材料和图片发给百炼，公开检索词、候选标题或 DOI 会发送至对应学术平台。

### 6. 离线回归测试

```bash
python -m unittest discover -s tests -v
```

测试模拟外部模型和检索接口，并检查 CLI 和 Streamlit 启动逻辑。本地存在 TeX 时使用真实 CVPR 和 ICLR 模板、Matplotlib、BibTeX 和中英文 PDF 编译流程。
