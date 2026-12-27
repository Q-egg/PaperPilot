"""Run the full PaperPilot service stack and open its authenticated workbench."""

import os
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parent


def main() -> int:
    env = os.environ.copy()
    env.setdefault("PYTHON", sys.executable)
    if sys.platform == "darwin":
        # PyCharm started from the Dock may not inherit the terminal's PATH.
        env["PATH"] = os.pathsep.join((
            "/Applications/Docker.app/Contents/Resources/bin",
            str(Path.home() / ".docker/bin"),
            env.get("PATH", os.defpath),
        ))

    if not shutil.which("docker", path=env.get("PATH")):
        print("找不到 Docker，请安装 Docker Desktop 或 Docker Engine 和 Compose。", file=sys.stderr)
        return 1
    if not shutil.which("bash", path=env.get("PATH")):
        print("启动脚本需要 Bash。Windows 请在 WSL 中运行。", file=sys.stderr)
        return 1

    print("正在启动 PaperPilot 完整服务版，就绪后会自动登录科研工作台。", flush=True)
    # The existing launcher owns environment setup, Compose readiness and browser login.
    result = subprocess.run(["bash", "scripts/demo.sh"], cwd=ROOT, env=env)
    if not result.returncode:
        print("PaperPilot 已启动，服务将在 Docker 中继续运行。")
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
