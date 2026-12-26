# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import streamlit as st
import os
import json
import sys
import time
from pathlib import Path
import threading
from dotenv import load_dotenv
import subprocess
import shutil
import tempfile
import datetime
import io
import zipfile
from streamlit.runtime.scriptrunner import add_script_run_ctx
from frontend_utils import send_notification_email
from ui_zh import (
    OUTCOMES, SCORES, SOURCES, STAGES, failure_message, latest_accepted,
    progress_messages, section_label, version_label,
)

load_dotenv()

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.model_config import TEXT_MODEL, IMAGE_MODEL, configuration_errors
from utils.paper_language import DEFAULT_PAPER_LANGUAGE, PAPER_LANGUAGES

st.set_page_config(
    page_title="PaperPilot · 科研论文写作与智能审校",
    page_icon="🎻",
    layout="wide",
    initial_sidebar_state="expanded",
)


def apply_custom_css():
    css = Path(__file__).with_name("style.css").read_text(encoding="utf-8")
    css = css.replace("UPLOAD_LIMIT", str(st.get_option("server.maxUploadSize")))
    st.markdown(f"<style>{css}</style>", unsafe_allow_html=True)


if st.sidebar.toggle("进入 PaperPilot 协作工作台", key="use_workbench",
                     disabled=bool(st.session_state.get("running")),
                     help="支持断点恢复、原文核验、审批和局部修订。关闭后使用原版写作流程。"):
    from workbench import render
    render()
    st.stop()

apply_custom_css()


# Session State Initialization
def initialize_session_state():
    default_states = {
        "locked": False,
        "running": False,
        "hide_inputs": False,
        "logs": dict.fromkeys(STAGES, ""),
        "current_step": 0,
        "figures": [],
        "figure_counter": 0,
        "run_directory": None,
        "email_confirmed": False,
        "error_message": "",
    }
    for state_key, default_value in default_states.items():
        if state_key not in st.session_state:
            st.session_state[state_key] = default_value


initialize_session_state()


def load_example():
    folder = Path(__file__).with_name("examples")
    try:
        data = json.loads((folder / "cvpr_example_zh.json").read_text(encoding="utf-8"))
        image = folder / data["figure_path"]
        if not image.is_file():
            raise FileNotFoundError
        st.session_state.update(
            idea_input_type_main="直接输入", log_input_type_main="直接输入",
            idea_text_main=data["idea"], log_text_main=data["log"],
            figure_counter=st.session_state.figure_counter + 1,
            figures=[{"file": str(image), "name": image.name, "caption": data["figure_caption"]}],
        )
        st.session_state.example_loaded = True
    except (OSError, KeyError, ValueError):
        st.session_state.error_message = "示例加载失败，请检查示例材料和配图文件是否完整。"


def render_sidebar():
    locked = st.session_state.locked
    with st.sidebar:
        st.title("写作设置")
        st.button("载入 CVPR 示例", on_click=load_example, disabled=locked, width="stretch")
        if st.session_state.pop("example_loaded", False):
            st.success("已载入中文示例和配图。")
        st.caption("载入示例会替换当前的研究思路、实验记录和配图。")
        paper_language = st.radio(
            "论文语言", list(PAPER_LANGUAGES), format_func=PAPER_LANGUAGES.__getitem__,
            index=list(PAPER_LANGUAGES).index(DEFAULT_PAPER_LANGUAGE),
            horizontal=True, key="paper_language", disabled=locked,
        )
        st.caption("中文稿采用会议模板排版，适合阅读和修改。" if paper_language == "zh"
                   else "标题、正文和图注将以英文撰写。")
        selected_model = st.selectbox("写作与审稿模型", [TEXT_MODEL], disabled=locked)
        selected_template = st.selectbox(
            "论文模板", ["cvpr2025", "iclr2025"],
            format_func={"cvpr2025": "CVPR 2025（双栏）", "iclr2025": "ICLR 2025（单栏）"}.get,
            disabled=locked,
        )
        enable_plotting = st.selectbox(
            "自动绘图", ["Yes", "No"],
            format_func={"Yes": "开启", "No": "关闭"}.get,
            disabled=locked,
        )
        if enable_plotting == "Yes":
            st.caption(f"千问绘制示意图，Matplotlib 绘制数据图。生图模型为 {IMAGE_MODEL}。")
        else:
            st.caption("仅使用你添加的配图，不调用生图模型。")
        with st.expander("文献检索来源"):
            st.write("通过 arXiv、OpenAlex 和 DBLP 检索，使用 Crossref 和 Semantic Scholar 补充并核验文献信息。")
        with st.expander("邮件通知（选填）"):
            st.caption("确认邮箱后，任务完成时会发送论文附件。留空也可以在网页下载。")
            configured = bool(os.getenv("SMTP_EMAIL") and os.getenv("SMTP_PASSWORD"))
            if not configured:
                st.caption("当前未配置发件邮箱。请在 .env 中设置 SMTP_EMAIL 和 SMTP_PASSWORD 后重启服务。")
            email_input = st.text_input(
                "收件邮箱", key="email_input", placeholder="请输入邮箱地址",
                disabled=locked or not configured,
            )
            if st.button("确认邮箱", disabled=locked or not configured):
                if email_input.strip():
                    st.session_state.email_confirmed = email_input
                else:
                    st.session_state.email_confirmed = False
                    st.warning("请先输入邮箱地址。")
            if email_input and st.session_state.email_confirmed == email_input:
                st.success("已确认收件邮箱。")
    return selected_model, selected_template, enable_plotting, email_input, paper_language


selected_model, selected_template, enable_plotting, email_input, paper_language = render_sidebar()

# ------------------------------------------------------------------------
# UI COMPONENT FUNCTIONS
# ------------------------------------------------------------------------


def render_uploaded_figures():
    if not st.session_state.figures:
        st.caption("尚未添加配图。")
    for index, figure in enumerate(st.session_state.figures):
        with st.container(border=True):
            left, right = st.columns([1, 2])
            with left:
                if figure["name"].lower().endswith(".pdf"):
                    st.caption("PDF 配图")
                else:
                    st.image(figure["file"], width="stretch")
            with right:
                st.text(figure["name"])
                if st.session_state.locked:
                    st.write(figure["caption"])
                else:
                    figure["caption"] = st.text_input(
                        "图注", value=figure["caption"],
                        key=f"edit_caption_{st.session_state.figure_counter}_{index}",
                    )
                    if st.button("移除配图", key=f"delete_figure_{index}"):
                        st.session_state.figures.pop(index)
                        st.session_state.figure_counter += 1
                        st.rerun()


def render_gallery_tab():
    st.subheader("已添加的配图")
    render_uploaded_figures()
    st.subheader("自动生成的图表")
    if enable_plotting == "No":
        st.caption("本次写作已关闭自动绘图。")
        return
    generated = read_result("plotting_results.json")
    if not generated:
        st.caption("暂无自动生成的图表。")
    for figure in generated or []:
        image_path = Path(st.session_state.run_directory) / figure.get("image_path", "")
        if image_path.is_file():
            st.markdown(f"**{figure.get('title') or '图表'}**")
            st.image(str(image_path), caption=figure.get("caption", ""))


def read_result(relative_path):
    directory = st.session_state.get("run_directory")
    if directory:
        path = Path(directory) / relative_path
        if path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                if not st.session_state.running:
                    st.warning(f"无法读取 {path.name}，请检查文件是否完整。")
    return None


def render_pdf_and_snapshots(pdf_path, snapshots_directory, download_key):
    if os.path.exists(pdf_path):
        with open(pdf_path, "rb") as file_object:
            st.download_button(
                label="下载 PDF",
                data=file_object.read(),
                file_name=os.path.basename(pdf_path),
                mime="application/pdf",
                key=download_key,
            )

        if os.path.exists(snapshots_directory):
            st.markdown("**页面预览**")
            image_files = sorted(
                [
                    file
                    for file in os.listdir(snapshots_directory)
                    if file.endswith(".jpg") or file.endswith(".png")
                ]
            )
            if image_files:
                grid_columns = st.columns(3)
                for index, image_file in enumerate(image_files[:3]):
                    with grid_columns[index]:
                        st.image(
                            os.path.join(snapshots_directory, image_file),
                            width="stretch",
                        )


# ------------------------------------------------------------------------
# BACKGROUND EXECUTION POLLING
# ------------------------------------------------------------------------


def handle_live_execution(
    steps, email_input, selected_template, selected_model, enable_plotting, paper_language
):
    if st.session_state.running:

        if not st.session_state.get("thread_started"):
            if (
                not st.session_state.get("saved_idea")
                or not st.session_state.get("saved_log")
            ):
                st.session_state.error_message = (
                    "请填写研究思路和实验记录。"
                )
                st.session_state.running = False
                st.session_state.locked = False
                st.session_state.hide_inputs = (
                    False  # Fixed: ensures inputs pop back up if validation fails
                )
                st.rerun()
            st.session_state.thread_started = True

            base_directory = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            parent_directory = os.path.dirname(base_directory)
            timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            run_directory = os.path.join(
                parent_directory, "demo_logs", f"paperpilot_run_{timestamp}"
            )
            st.session_state.run_directory = run_directory
            raw_materials_directory = os.path.join(run_directory, "raw_materials")
            figures_directory = os.path.join(raw_materials_directory, "figures")

            os.makedirs(run_directory, exist_ok=True)
            os.makedirs(raw_materials_directory, exist_ok=True)
            os.makedirs(figures_directory, exist_ok=True)

            command = [
                sys.executable,
                "-u",
                os.path.join(base_directory, "paper_writing_cli.py"),
                "--raw_materials_dir",
                raw_materials_directory,
                "--output_dir",
                run_directory,
                "--latex_template_dir",
                os.path.join(base_directory, "templates", selected_template),
                "--paper_language",
                paper_language,
                "--writer_model_name",
                selected_model,
                "--reflection_model_name",
                selected_model,
                "--idea_filename",
                "idea_sparse.md",
                "--experimental_log_filename",
                "experimental_log.md",
            ]
            if enable_plotting == "Yes":
                command.extend(
                    [
                        "--use_plotting",
                        "True",
                        "--plotting_model_name",
                        selected_model,
                        "--image_model_name",
                        IMAGE_MODEL,
                    ]
                )

            def run_pipeline(
                execution_command,
                working_directory,
                steps_list,
                recipient_email,
                idea_content,
                log_content,
                figures_list,
            ):
                try:
                    os.makedirs(run_directory, exist_ok=True)
                    raw_materials_directory = os.path.join(
                        run_directory, "raw_materials"
                    )
                    figures_directory = os.path.join(raw_materials_directory, "figures")

                    os.makedirs(raw_materials_directory, exist_ok=True)
                    os.makedirs(figures_directory, exist_ok=True)

                    with open(
                        os.path.join(raw_materials_directory, "idea_sparse.md"), "w"
                    ) as file_object:
                        file_object.write(idea_content)

                    with open(
                        os.path.join(raw_materials_directory, "experimental_log.md"),
                        "w",
                    ) as file_object:
                        file_object.write(log_content)

                    for figure in figures_list:
                        figure_path = os.path.join(figures_directory, os.path.basename(figure["name"]))
                        if isinstance(figure["file"], str):
                            shutil.copy(figure["file"], figure_path)
                        else:
                            with open(figure_path, "wb") as file_object:
                                file_object.write(figure["file"].getvalue())

                    with open(os.path.join(figures_directory, "info.json"), "w", encoding="utf-8") as f:
                        json.dump([
                            {"name": os.path.basename(fig["name"]), "caption": fig["caption"]}
                            for fig in figures_list
                        ], f, ensure_ascii=False)
                    process = subprocess.Popen(
                        execution_command,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        cwd=working_directory,
                        env={**os.environ, "PAPERPILOT_PARENT": str(os.getpid())},
                    )

                    current_step_name = steps_list[0]
                    st.session_state.current_step = 0

                    while True:
                        line = process.stdout.readline()
                        if not line and process.poll() is not None:
                            break
                        if line:
                            if (
                                "Processing figure:" in line
                                or (
                                    line.strip().startswith("[")
                                    and not line.strip().startswith("[DEBUG]")
                                )
                                or "Figure processing complete" in line
                                or "Saved figures/" in line
                                or "[DEBUG] Starting run_plotting_agent" in line
                            ):
                                st.session_state.logs["Figure Plotting"] += line
                            else:
                                if "Starting Fast Hybrid Literature Agent" in line:
                                    st.session_state.current_step = 1
                                    current_step_name = steps_list[1]
                                elif "Agent SectionWritingAgent starting" in line:
                                    st.session_state.current_step = 2
                                    current_step_name = steps_list[2]
                                elif (
                                    "=== Initial Baseline Review ===" in line
                                    or "Starting dedicated formatting loop" in line
                                ):
                                    st.session_state.current_step = 3
                                    current_step_name = steps_list[3]

                                st.session_state.logs[current_step_name] += line

                    process.stdout.close()
                    if process.poll() == 0 and os.path.isfile(os.path.join(run_directory, "final_paper.pdf")):
                        st.session_state.current_step = len(steps_list)
                        if recipient_email:
                            attachments = []
                            run_dir = st.session_state.run_directory

                            # 1. Final PDF
                            final_pdf = os.path.join(run_dir, "final_paper.pdf")
                            if os.path.exists(final_pdf):
                                attachments.append(final_pdf)

                            # 2. LaTeX Zip
                            latex_writeup = os.path.join(run_dir, "latex_writeup")
                            final_tex = os.path.join(
                                run_dir,
                                "content_refinement_workdir",
                                "final_refined_paper.tex",
                            )

                            if os.path.exists(latex_writeup) and os.path.exists(
                                final_tex
                            ):
                                try:
                                    with tempfile.TemporaryDirectory() as tmp_dir:
                                        zip_source_dir = os.path.join(
                                            tmp_dir, "latex_source"
                                        )
                                        shutil.copytree(latex_writeup, zip_source_dir)

                                        for f_name in [
                                            "template.tex",
                                            "raw_draft_paper.tex",
                                        ]:
                                            f_path = os.path.join(
                                                zip_source_dir, f_name
                                            )
                                            if os.path.exists(f_path):
                                                os.remove(f_path)

                                        shutil.copy(
                                            final_tex,
                                            os.path.join(zip_source_dir, "main.tex"),
                                        )

                                        zip_output_base = os.path.join(
                                            run_dir, "latex_source"
                                        )
                                        shutil.make_archive(
                                            zip_output_base, "zip", zip_source_dir
                                        )

                                        if os.path.exists(zip_output_base + ".zip"):
                                            attachments.append(zip_output_base + ".zip")
                                except Exception as e:
                                    print(f" >> LaTeX 源文件打包失败， {e}")
                                    st.session_state.logs[
                                        "Content Refinement"
                                    ] += f"\n❌ LaTeX 源文件打包失败， {e}"

                            sent, message = send_notification_email(
                                recipient_email, "论文", attachments=attachments,
                            )
                            st.session_state.notification = (sent, message)
                except Exception as exception_object:
                    st.session_state.logs[
                        "Content Refinement"
                    ] += f"\n❌ 后台任务出错， {exception_object}"
                finally:
                    st.session_state.running = False
                    st.session_state.thread_started = False

            worker_thread = threading.Thread(
                target=run_pipeline,
                args=(
                    command,
                    base_directory,
                    steps,
                    email_input if st.session_state.email_confirmed == email_input else "",
                    st.session_state.saved_idea,
                    st.session_state.saved_log,
                    list(st.session_state.figures),
                ),
            )
            add_script_run_ctx(worker_thread)
            worker_thread.start()
            st.rerun()

        time.sleep(2)
        st.rerun()


# ------------------------------------------------------------------------
# 材料录入


def material_input(name, label, hint):
    st.subheader(f"{label}（必填）")
    mode = st.radio(
        f"{label}录入方式", ["直接输入", "上传文件"], horizontal=True,
        label_visibility="collapsed", key=f"{name}_input_type_main",
    )
    if mode == "直接输入":
        return st.text_area(
            label, placeholder=hint, height=260, label_visibility="collapsed",
            key=f"{name}_text_main",
        )
    uploaded = st.file_uploader(
        f"上传{label}（.md 或 .txt）", type=["md", "txt"], key=f"{name}_uploader_main",
    )
    if uploaded is None:
        return ""
    try:
        text = uploaded.getvalue().decode("utf-8-sig")
    except UnicodeDecodeError:
        st.error("无法读取文件，请另存为 UTF-8 编码后重新上传。")
        return ""
    if text.strip():
        st.caption(f"已读取 {len(text)} 个字符。")
        with st.expander(f"预览{label}"):
            st.text(text)
    else:
        st.warning("文件内容为空，请重新上传。")
    return text


def render_figure_input():
    count = len(st.session_state.figures)
    with st.expander(f"配图（选填） · 已添加 {count} 张", expanded=enable_plotting == "No"):
        if enable_plotting == "Yes":
            st.info("当前会根据大纲自动绘图。要使用自己添加的配图，请在左侧关闭「自动绘图」。")
        left, right = st.columns([1, 1])
        index = st.session_state.figure_counter
        with left:
            figure = st.file_uploader(
                "上传配图（PNG、JPG、JPEG 或 PDF）",
                type=["png", "jpg", "jpeg", "pdf"], key=f"figure_uploader_{index}",
            )
        with right:
            caption = st.text_input("图注", placeholder="简要说明图片展示的内容", key=f"caption_{index}")
            if st.button("添加配图", disabled=not figure or not caption.strip()):
                if any(item["name"] == figure.name for item in st.session_state.figures):
                    st.warning("已有同名配图，请先移除原图或修改文件名。")
                else:
                    st.session_state.figures.append({
                        "file": figure, "name": figure.name, "caption": caption.strip(),
                    })
                    st.session_state.figure_counter += 1
                    st.rerun()
        if count:
            render_uploaded_figures()


def render_inputs():
    st.title("PaperPilot · 论文写作助手")
    st.write("填写研究思路和实验记录，系统会检索文献、撰写初稿并检查排版。首次使用可从左侧载入 CVPR 示例。")
    if st.session_state.error_message:
        st.error(st.session_state.error_message)
        st.session_state.error_message = ""

    left, right = st.columns(2, gap="large")
    with left:
        idea = material_input(
            "idea", "研究思路",
            "你想解决什么问题？已有方法有什么不足？请说明你的方法和主要创新点。",
        )
    with right:
        log = material_input(
            "log", "实验记录",
            "请填写数据集、实验设置、对比方法、评价指标和实际结果。可以直接粘贴数据表格。",
        )
    render_figure_input()
    missing = configuration_errors(enable_plotting == "Yes")
    for issue in missing:
        st.warning(issue)
    st.caption("开始后会将材料提交给模型服务，模型调用和自动绘图可能产生费用。请在使用前确认材料适合上传。")
    if st.button("开始写作", type="primary", width="stretch", disabled=bool(missing)):
        if not idea.strip() or not log.strip():
            st.error("请先填写研究思路和实验记录，两项均为必填。")
            return
        st.session_state.update(
            saved_idea=idea, saved_log=log, locked=True, running=True, hide_inputs=True,
        )
        st.rerun()
    st.caption("[查看项目论文](https://arxiv.org/abs/2604.05018)")


# 进度与成果


def render_downloads():
    directory = st.session_state.get("run_directory")
    if not directory or st.session_state.running:
        return
    folder = Path(directory)
    pdf = folder / "final_paper.pdf"
    source = folder / "latex_writeup"
    if not (pdf.is_file() or source.is_dir()):
        return
    st.subheader("下载成果" if pdf.is_file() else "下载中间文件")
    left, right = st.columns(2)
    if pdf.is_file():
        left.download_button(
            "下载论文 PDF", pdf.read_bytes(), file_name=pdf.name,
            mime="application/pdf", key="download_final_pdf_tab", width="stretch",
        )
    if source.is_dir():
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
            for path in source.rglob("*"):
                if path.is_file():
                    bundle.write(path, path.relative_to(source))
            final_tex = folder / "content_refinement_workdir" / "final_refined_paper.tex"
            if final_tex.is_file():
                bundle.write(final_tex, "main.tex")
        right.download_button(
            "下载 LaTeX 源文件", archive.getvalue(), file_name="latex_source.zip",
            mime="application/zip", key="download_final_latex_tab", width="stretch",
        )


def render_progress(steps):
    current = st.session_state.current_step
    running = st.session_state.running
    logs = st.session_state.logs
    render_downloads()
    st.subheader("写作进度")
    for index, step in enumerate(steps):
        stages = [step]
        if step == "Literature Review" and enable_plotting == "Yes":
            stages.append("Figure Plotting")
        for stage in stages:
            raw = logs[stage]
            parallel_done = (
                stage == "Figure Plotting" and "Finished run_plotting_agent" in logs[step]
                or stage == "Literature Review" and "Finished run_literature_agent" in raw
            )
            if index < current or parallel_done:
                status = "已完成"
            elif index == current:
                status = "进行中" if running else "已中断"
            else:
                status = "未开始"
            with st.expander(f"{STAGES[stage]} · {status}", expanded=index == current and not parallel_done):
                messages = progress_messages(raw)
                if messages:
                    for message in messages[-8:]:
                        st.write(message)
                elif status == "进行中":
                    st.caption("正在处理，请稍候。")
                else:
                    st.caption("暂无进度记录。")
                if raw:
                    st.download_button(
                        "下载原始日志", raw.encode("utf-8-sig"), file_name=f"{STAGES[stage]}.txt",
                        mime="text/plain", key=f"log_{stage}",
                    )


def render_outline():
    st.subheader("论文大纲")
    data = read_result("outline.json")
    if not data:
        st.info("大纲生成后会显示在这里。")
        return
    for index, section in enumerate(data.get("section_plan", []), 1):
        title = section_label(section.get("section_title") or f"第 {index} 节")
        with st.expander(title):
            for sub in section.get("subsections", []):
                st.write(section_label(sub.get("subsection_title", "")))
                for point in sub.get("content_bullets", []):
                    st.markdown(f"- {point}")
                keys = sub.get("citation_candidates", sub.get("citation_hints", []))
                if keys:
                    st.caption("参考文献线索 · " + "、".join(keys))
    plan = data.get("intro_related_work_plan", {})
    if plan:
        with st.expander("引言与相关工作"):
            intro = plan.get("introduction_strategy", {})
            for key, title in (("hook_hypothesis", "研究背景"), ("problem_gap_hypothesis", "待解决的问题")):
                if intro.get(key):
                    st.markdown(f"**{title}**")
                    st.write(intro[key])
            if intro.get("search_directions"):
                st.markdown("**检索方向**")
                for query in intro["search_directions"]:
                    st.markdown(f"- {query}")
            related = plan.get("related_work_strategy", {})
            if related.get("overview"):
                st.markdown("**相关工作概述**")
                st.write(related["overview"])
            for sub in related.get("subsections", []):
                st.markdown(f"**{sub.get('subsection_title', '研究方向')}**")
                for key, label in (("methodology_cluster", "方法类别"),
                                   ("sota_investigation_mission", "检索目标"),
                                   ("limitation_hypothesis", "现有局限"),
                                   ("bridge_to_our_method", "与本文的联系")):
                    if sub.get(key):
                        st.write(f"{label} · {sub[key]}")
                for query in sub.get("limitation_search_queries", []):
                    st.markdown(f"- {query}")
    if data.get("plotting_plan"):
        with st.expander("图表计划"):
            for fig in data["plotting_plan"]:
                kind = "数据图" if fig.get("plot_type") == "plot" else "示意图"
                source = {"idea.md": "研究思路", "experimental_log.md": "实验记录",
                          "both": "研究思路和实验记录"}.get(fig.get("data_source"), "研究材料")
                st.markdown(f"**{fig.get('title') or kind}**")
                st.caption(f"{kind} · {source} · {fig.get('aspect_ratio', '')}")
                st.write(fig.get("objective", ""))
    download_data(data, "outline.json", "下载大纲数据")


def download_data(data, filename, label):
    st.download_button(label, json.dumps(data, indent=2, ensure_ascii=False).encode(),
                       file_name=filename, mime="application/json")


def render_citations():
    st.subheader("文献与引用")
    papers = read_result("literature_agent_output/citation_map.json")
    if not papers:
        st.info("完成文献检索后，可以在这里查看引用来源。")
        return
    st.caption(f"共 {len(papers)} 篇。交叉核验仅表示多个来源的文献信息相符，请对照原文确认论文中的观点。")
    for key, paper in papers.items():
        verified = paper.get("verification") == "cross_checked"
        status = "已交叉核验" if verified else "单一来源"
        with st.expander(f"{status} · {paper.get('title') or key}"):
            authors = "、".join(paper.get("authors") or []) or "作者待确认"
            venue = paper.get("venue") or "发表渠道待确认"
            count = paper.get("citation_count")
            st.write(authors)
            st.caption(f"{paper.get('year', '')} · {'预印本' if venue == 'Preprint' else venue} · 引用键 {key}")
            st.write(f"被引 {count} 次" if count is not None else "暂无被引次数")
            if paper.get("sections"):
                st.write("引用章节 · " + "、".join(section_label(v) for v in paper["sections"]))
            if paper.get("abstract"):
                st.markdown("**摘要原文**")
                st.write(paper["abstract"])
            if paper.get("reason"):
                st.markdown("**选用理由**")
                st.write(paper["reason"])
            if paper.get("doi"):
                st.write(f"DOI · {paper['doi']}")
            for source in paper.get("sources", []):
                name = SOURCES.get(source.get("engine"), "文献来源")
                url = source.get("url") or ""
                if url.startswith(("https://", "http://")):
                    st.markdown(f"[在 {name} 查看文献]({url})")
                if source.get("queries"):
                    st.caption("检索词 · " + "、".join(source["queries"]))
    download_data(papers, "citation_map.json", "下载引用数据")


def render_format_feedback(feedback):
    def show(label, item):
        if isinstance(item, str):
            item = {"detected_issue": item}
        if not isinstance(item, dict):
            return
        issue = item.get("detected_issue")
        if issue and issue.lower() != "none":
            st.write(f"{label} · {issue}")
            fix = item.get("suggested_fix")
            if fix and fix.lower() != "none":
                st.write(f"修改建议 · {fix}")

    for label, item in (feedback.get("figure_and_tables") or {}).items():
        show(label.replace("Figure ", "图 ").replace("Table ", "表 "), item)
    others = feedback.get("other_issues") or []
    for item in others if isinstance(others, list) else [others]:
        page = item.get("page") if isinstance(item, dict) else None
        show(f"第 {page} 页" if page else "其他问题", item)


def render_refinements():
    st.subheader("审稿与修订")
    if not st.session_state.run_directory:
        st.info("初稿完成后会在这里显示各轮修订记录。")
        return
    folder = Path(st.session_state.run_directory) / "content_refinement_workdir"
    initial = folder / "initial_draft.pdf"
    if not initial.is_file():
        st.info("初稿完成后会在这里显示各轮修订记录。")
        return
    content = read_result("content_refinement_workdir/content_refinement_worklog.json") or {}
    formatting = read_result("content_refinement_workdir/format_refinement_worklog.json") or {}
    screenshots = folder / "pdf_screenshots"
    chosen = latest_accepted(content)

    st.markdown("**内容修订**")
    with st.expander("初稿"):
        st.write("初稿已编译。")
        render_pdf_and_snapshots(initial, screenshots / "content_refinement/v0", "download_content_0")
    for key, entry in content.items():
        with st.expander(version_label(entry["round"])):
            st.write(OUTCOMES.get(entry.get("outcome"), "正在评估本轮修改。"))
            st.caption(f"各项分数累计上升 {entry.get('total_gain', 0)} 分，累计下降 {entry.get('total_drop', 0)} 分。")
            before, after = entry.get("scores_before", {}), entry.get("scores_after", {})
            for axis, name in SCORES.items():
                if axis in before and axis in after:
                    st.write(f"{name}　{before[axis]} → {after[axis]}")
            render_pdf_and_snapshots(
                folder / f"refined_paper_{key}.pdf", screenshots / "content_refinement" / key,
                f"download_content_{key}",
            )

    if formatting or (folder / "final_refined_paper.pdf").is_file():
        st.markdown("**排版检查**")
        with st.expander(f"排版前的版本 · {version_label(chosen)}"):
            source = folder / f"refined_paper_v{chosen}.pdf" if chosen else initial
            render_pdf_and_snapshots(source, screenshots / "format_refinement/v0", "download_format_0")
        accepted = []
        for key, entry in formatting.items():
            number = int(key.lstrip("v"))
            if entry.get("outcome") == "ACCEPTED_COMPILE_SUCCESS":
                accepted.append(number)
            with st.expander(f"第 {number} 轮排版"):
                st.write(OUTCOMES.get(entry.get("outcome"), "正在检查排版。"))
                render_format_feedback(entry.get("formatting_feedback") or {})
                render_pdf_and_snapshots(
                    folder / f"formatted_candidate_{key}.pdf", screenshots / "format_refinement" / key,
                    f"download_format_{key}",
                )
        if (folder / "final_refined_paper.pdf").is_file():
            final = f"第 {max(accepted)} 轮排版稿" if accepted else version_label(chosen)
            st.success(f"最终采用{final}。")


def render_workspace():
    steps = ["Outline Generation", "Literature Review", "Section Writing", "Content Refinement"]
    st.title("PaperPilot · 论文写作助手")
    st.caption(f"论文语言 · {PAPER_LANGUAGES[paper_language]}")
    if st.session_state.running or st.session_state.get("thread_started"):
        st.info("正在生成论文。各阶段耗时取决于检索和模型响应速度，请保持此页面打开。")
    elif st.session_state.current_step == len(steps):
        st.success("论文已生成。可在「写作进度」中下载 PDF 和 LaTeX 源文件。")
        if st.session_state.get("notification"):
            sent, message = st.session_state.notification
            (st.success if sent else st.warning)(message)
    else:
        message = failure_message("\n".join(st.session_state.logs.values()))
        st.error(f"写作任务已中断。{message}")

    progress, inputs, gallery, outline, citations, revisions = st.tabs(
        ["写作进度", "研究材料", "图表", "论文大纲", "文献与引用", "审稿与修订"]
    )
    with progress:
        render_progress(steps)
    with inputs:
        st.subheader("研究思路")
        st.markdown(st.session_state.get("saved_idea") or "尚未提供研究思路。")
        st.subheader("实验记录")
        st.markdown(st.session_state.get("saved_log") or "尚未提供实验记录。")
    with gallery:
        render_gallery_tab()
    with outline:
        render_outline()
    with citations:
        render_citations()
    with revisions:
        render_refinements()

    handle_live_execution(steps, email_input, selected_template, selected_model, enable_plotting, paper_language)


if st.session_state.hide_inputs:
    render_workspace()
else:
    render_inputs()
