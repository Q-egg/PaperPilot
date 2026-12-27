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

    if sys.platform == "darwin":
        probe = subprocess.run(["docker", "info"], cwd=ROOT, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if probe.returncode:
            print("正在启动 Docker Desktop，请稍候…", flush=True)
            started = subprocess.run(["docker", "desktop", "start", "--timeout", "120"],
                                     cwd=ROOT, env=env)
            if started.returncode:
                print("Docker Desktop 尚未就绪，请查看启动提示后重试。", file=sys.stderr)
                return started.returncode

    print("正在启动 PaperPilot 完整服务版，就绪后会自动登录科研工作台。", flush=True)
    # The existing launcher owns environment setup, Compose readiness and browser login.
    result = subprocess.run(["bash", "scripts/demo.sh"], cwd=ROOT, env=env)
    if not result.returncode:
        print("PaperPilot 已启动，服务将在 Docker 中继续运行。")
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
