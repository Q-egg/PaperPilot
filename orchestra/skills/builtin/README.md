# 内置 Skill

默认不加载任何技能。把受信任的 Markdown 放进各自的子目录，例如
`paper_outlining/SKILL.md`。下例仅说明格式，不会被注册。

```markdown
---
name: paper_outlining
description: 检查论文贡献是否有实验计划支撑
version: "1.0.0"
agents: [outline_agent, writing_agent]
required_tools: []
---

逐项检查贡献和对应实验。缺少依据时标明待补材料。
```

- 目录名必须与 name 一致。只读取一级子目录下不超过 64 KiB 的 SKILL.md，按名称排序。
- agents 使用 intent_agent、rewrite_agent、outline_agent、plotting_agent、writing_agent、review_agent 或 revision_agent。检索与事实核查目前使用确定性逻辑。
- required_tools 可选。只有节点具备声明的权限时才会加载。声明工具依赖不会授予权限或触发工具调用。
- 修改后重新创建项目实例即可生效。工作流按节点记录技能摘要，技能正文不写入检查点。保留的提示词空间不足时，节点按原有上下文预算机制暂停。
- 仅安装经过审阅的内容。加载器不执行脚本、不解析远程引用，也不扫描用户上传的论文和研究材料。
