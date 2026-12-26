"""前端展示用的中文文案。保留工作流标识、模型输出和原始日志。"""

import re

STAGES = {
    "Outline Generation": "规划大纲",
    "Literature Review": "检索文献与撰写综述",
    "Figure Plotting": "生成图表",
    "Section Writing": "撰写论文初稿",
    "Content Refinement": "审稿、修订与排版",
}

SCORES = {
    "Overall": "综合评分",
    "Originality": "创新性",
    "Quality": "研究质量",
    "Clarity": "表述清晰度",
    "Significance": "研究意义",
    "Soundness": "严谨性",
    "Presentation": "呈现效果",
    "Contribution": "研究贡献",
    "Confidence": "审稿置信度",
}

OUTCOMES = {
    "ACCEPTED_SCORE_INCREASE": "已采用，综合评分提高",
    "ACCEPTED_NEUTRAL_IMPROVEMENT": "已采用，综合评分持平",
    "REJECTED_SCORE_DECREASE": "未采用，综合评分下降",
    "REJECTED_DEGRADATION": "未采用，各项评分总体下降",
    "ACCEPTED_COMPILE_SUCCESS": "已采用，排版编译成功",
    "REJECTED_COMPILE_FAILURE": "未采用，排版编译失败",
}

SECTIONS = {
    "abstract": "摘要", "introduction": "引言", "related work": "相关工作",
    "method": "研究方法", "methods": "研究方法", "methodology": "研究方法",
    "experiments": "实验", "results": "结果", "discussion": "讨论",
    "conclusion": "结论", "conclusions": "结论", "limitations": "局限性",
    "appendix": "附录", "references": "参考文献",
}

SOURCES = {"arxiv": "arXiv", "openalex": "OpenAlex", "s2": "Semantic Scholar",
           "crossref": "Crossref", "dblp": "DBLP"}


def section_label(name):
    """只翻译已知的标准章节名，保留具体研究课题。"""
    parts = re.split(r"( - |: )", name)
    for i in range(0, len(parts), 2):
        title = re.sub(r"^[0-9.]+\s*", "", parts[i]).strip()
        parts[i] = SECTIONS.get(title.casefold(), parts[i])
    return "".join(parts).replace(" - ", " · ").replace(": ", " · ")


def version_label(number):
    return "初稿" if number == 0 else f"第 {number} 轮修订稿"


def latest_accepted(entries):
    return max((int(v["round"]) for v in entries.values()
                if v.get("outcome") in {"ACCEPTED_SCORE_INCREASE", "ACCEPTED_NEUTRAL_IMPROVEMENT"}),
               default=0)


# CLI logs are also used as machine-readable progress markers. Translate on display only.
EVENTS = {
    "Starting Paper Generation": "已开始处理研究材料。",
    "outline.json output written": "大纲已生成，可在「论文大纲」中查看。",
    "Starting Fast Hybrid Literature Agent": "正在检索学术文献。",
    "Injecting citations back into Outline": "正在将文献与论文章节对应。",
    "Writing Introduction & Related Work": "正在撰写引言和相关工作。",
    "Literature Review Outputs saved": "文献综述和引用信息已保存。",
    "Processing figure:": "正在读取绘图材料。",
    "Planning figure content": "正在规划图表内容。",
    "Styling figure content": "正在设计图表样式。",
    "Generating initial visual": "正在绘制图表。",
    "Running critic round": "正在检查图表内容与布局。",
    "Changes needed. Re-generating": "正在根据检查结果重新绘图。",
    "Generating caption": "正在撰写图注。",
    "Figure processing complete": "图表处理完成。",
    "Agent SectionWritingAgent starting": "正在整合研究材料和文献。",
    "Generating paper content": "正在撰写论文各章节。",
    "Paper saved to": "初稿已保存。",
    "Initial Baseline Review": "正在编译初稿并进行首次审稿。",
    "Initial PDF saved": "已生成初稿 PDF。",
    "Generating ensemble review": "正在汇总多次审稿意见。",
    "Compiling new draft": "正在编译修订稿。",
    "Compilation Failed. Retrying": "修订稿编译失败，正在使用上一版重试。",
    "Starting dedicated formatting loop": "正在检查图表、页边距和排版。",
    "No critical formatting issues": "未发现需要修改的排版问题。",
    "Found formatting issues": "正在修正排版问题。",
    "Final PDF saved": "最终论文已保存，可以下载。",
}


def progress_messages(log):
    messages = []
    for line in log.splitlines():
        message = next((value for key, value in EVENTS.items() if key in line), None)
        if not message:
            if match := re.search(r"Identified (\d+) distinct search tasks", line):
                message = f"已规划 {match[1]} 项文献检索任务。"
            elif match := re.search(r"Final Count: (\d+) unique", line):
                message = f"去重后获得 {match[1]} 篇文献。"
            elif match := re.search(r"Literature provider unavailable: (\w+):", line):
                message = f"{SOURCES.get(match[1], match[1])} 暂不可用，继续使用其他文献来源。"
            elif match := re.search(r"Refinement Iteration (\d+)/(\d+)", line):
                message = f"正在进行第 {match[1]} 轮内容修订，最多 {match[2]} 轮。"
            elif match := re.search(r"\[Reviewer\] Score for .*?: ([\d.]+)/10", line):
                message = f"本轮审稿得分为 {match[1]} 分，满分 10 分。"
            elif "邮件" in line or "打包失败" in line:
                message = line.strip()
        if message and (not messages or message != messages[-1]):
            messages.append(message)
    return messages


def failure_message(log):
    for marker, message in (
        ("ALIYUN_API_KEY", "请检查项目 .env 中的百炼密钥，保存后重启网页服务。"),
        ("No citable metadata", "没有找到同时包含作者和摘要的可引用文献。请检查检索服务，或补充研究关键词。"),
        ("Unverified citation keys", "正文中出现了未核验的引用。请检查文献列表和正文引用。"),
        ("no verified citations", "生成的综述中没有已核验的引用，请检查检索结果。"),
        ("Chart contains values", "图表包含实验记录中找不到的数值，请检查实验记录。"),
        ("Invalid outline", "模型返回的大纲格式不完整，请检查输入材料后重试。"),
        ("could not parse", "模型返回的内容格式不符合要求，请重试。"),
        ("Unsupported figure aspect ratio", "生成的图表比例不受支持，请检查绘图计划。"),
        ("No Chinese font found", "未找到可用的中文字体，请安装思源宋体或 Noto Serif CJK SC 后重试。"),
        ("Paper language mismatch", "生成内容与所选论文语言不一致，请检查研究材料并重试。"),
        ("xelatex", "中文论文需要 XeLaTeX。请检查 TeX 环境、中文字体和编译日志。"),
        ("pdflatex", "论文编译失败。请检查 LaTeX 环境和编译日志。"),
        ("Initial PDF failed", "初稿编译失败，请检查 LaTeX 模板和参考文献。"),
        ("Peer review failed", "审稿服务调用失败，请检查模型服务和网络连接。"),
        ("Layout review failed", "排版检查失败，请检查视觉模型和生成的 PDF。"),
        ("APIConnectionError", "无法连接模型服务，请检查网络和服务地址。"),
        ("Timeout", "服务响应超时，请稍后重试。"),
    ):
        if marker in log:
            return message
    if re.search(r"(DeepSeek|Qwen Image).*?\b(401|403)\b", log):
        return "百炼鉴权失败，请检查密钥、地域和模型权限。"
    if re.search(r"(DeepSeek|Qwen Image).*?\b429\b", log):
        return "模型请求达到限额，请检查额度或稍后重试。"
    return "请在「写作进度」中查看出错的步骤，或下载原始日志排查。"
