# PaperPilot 科研工作台

在 PyCharm 直接运行根目录的 [app.py](../app.py)，或在根目录执行 `python app.py`。启动器会打开[工作台](http://127.0.0.1:18080/)。首次安装、登录和停止服务的步骤见[部署说明](../docs/service.md)。

FastAPI 提供[页面](service/index.html)、[交互脚本](service/app.js)、[样式](service/app.css)和 [HTTP 接口](../server/api/)。Celery 在后台运行写作与审校任务，编译环境随服务镜像安装。

- 在「科研助手」预览写作需求和检索词，确认后带入新建任务。
- 在「论文库」导入带文字层的 PDF，在「长期记忆」保存项目约束。
- 在「任务与审批」查看进度、审批大纲、核验引用、修订章节和下载定稿。
- 在「运行看板」查看当前项目最近一小时的任务和调用情况。

工作台的数据保存在 Docker 数据卷中。独立 [CLI](../docs/cli.md) 使用自己的工作目录。模型调用与外部检索的数据范围见[项目说明](../README.md)。
