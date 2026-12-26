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

import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email import encoders
from dotenv import load_dotenv

load_dotenv()


def send_notification_email(recipient_email, paper_name, attachments=None):
    sender_email = os.getenv("SMTP_EMAIL")
    sender_password = os.getenv("SMTP_PASSWORD")

    if not sender_password:
        return False, "未配置发件邮箱密码，邮件未发送。"

    try:
        msg = MIMEMultipart()
        msg["From"] = sender_email
        msg["To"] = recipient_email
        msg["Subject"] = f"PaperPilot 论文写作助手 · {paper_name}已生成"

        body = f"""
        <html>
        <body>
            <h2>PaperPilot 论文写作助手</h2>
            <p>你的论文已生成。</p>
            <p>请查看随邮件发送的论文附件。</p>
            <hr>
            <p><small>本邮件由PaperPilot 论文写作助手自动发送。</small></p>
        </body>
        </html>
        """
        msg.attach(MIMEText(body, "html"))

        if attachments:
            for file_path in attachments:
                if os.path.exists(file_path):
                    with open(file_path, "rb") as f:
                        part = MIMEBase("application", "octet-stream")
                        part.set_payload(f.read())
                        encoders.encode_base64(part)
                        part.add_header(
                            "Content-Disposition",
                            f'attachment; filename="{os.path.basename(file_path)}"',
                        )
                        msg.attach(part)
                else:
                    print(f" >> 未找到附件 {file_path}")

        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(sender_email, sender_password)
            server.send_message(msg)
        return True, "论文附件已发送至确认的邮箱。"
    except (OSError, smtplib.SMTPException):
        return False, "邮件发送失败，请检查邮箱地址和发件配置。你仍可下载论文。"
