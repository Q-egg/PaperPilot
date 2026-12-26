# PaperPilot 科研工作台

## 服务版工作台

在仓库根目录执行 `bash scripts/demo.sh`。FastAPI 提供 [网页](service/index.html) 和 [HTTP 接口](../server/api/)，Celery 在后台执行任务。启动步骤见[部署说明](../docs/service.md)。

## 本地 Streamlit 工作台

在项目根目录启动，默认只监听本机。

```bash
source paper/bin/activate
python -m streamlit run frontend/workbench.py --server.address=127.0.0.1
```

- **新建任务** 支持 Markdown 材料、参考论文、配图、预算和可选人工审批。保留研究计划审批点可在不请求模型的情况下先查看执行计划。
- **任务与审批** 可查看进度、编辑章节范围、预览影响、核对引文、查看版本、暂停或续跑。只有定稿成功后才能下载最终 PDF。
- **文献与记忆** 管理本地 PDF 及可修正、可删除的项目记忆。上传的文献需要文字层。
- **运行看板** 展示任务成功率、P95 延迟、限流、熔断、降级和逐次调用费用。未配置费用时会标注缺失。仅向配置好的 Langfuse 部署导出脱敏元数据。

用户标识由 `ORCHESTRA_USER` 提供，项目标识在左栏设置。状态保存在 `ORCHESTRA_ROOT` 或项目内的 `.orchestra/`，任务目录含私有研究数据。仅用于受信任的本机环境。模型及外部检索的数据范围见[项目说明](../README.md)。

工作台和 [CLI](../docs/cli.md) 共用 [Project](../research_core/services/project_service.py) 和同一套 [Agent](../research_core/agents/agent_registry.py)。中文稿使用 XeLaTeX，英文稿使用 pdfLaTeX。本机需安装相应的 TeX 环境和 BibTeX。
