"""Settings shared by the CLI, HTTP service and workers. No network on import."""
import os
from contextlib import contextmanager
from urllib.parse import urlsplit

from dotenv import load_dotenv

from research_core.common.exceptions import GatewayError
from research_core.config.constants import PROJECT_ROOT

load_dotenv(PROJECT_ROOT / ".env")


def setting(name: str) -> str:
    return os.getenv(name, "").strip()


TEXT_MODEL = setting("DEEPSEEK_MODEL") or "deepseek-v4.1-flash-1214"
IMAGE_MODEL = setting("QWEN_IMAGE_MODEL") or "qwen-image-2.1-turbo"


def _api_key():
    return setting("ALIYUN_API_KEY") or setting("DASHSCOPE_API_KEY") or setting("DEEPSEEK_API_KEY")


@contextmanager
def provider_configuration(*, in_workflow: bool):
    """Preserve local configuration errors and report only a safe code in workflows."""
    try:
        yield
    except ValueError:
        if not in_workflow:
            raise
        raise GatewayError("invalid_request" if _api_key() else "authentication") from None


def model_endpoint(image=False):
    prefix = "QWEN_IMAGE" if image else "DEEPSEEK"
    default_path = "api/v1" if image else "compatible-mode/v1"
    url = (setting(prefix + "_BASE_URL") or f"https://dashscope.aliyuncs.com/{default_path}").rstrip("/")
    parsed = urlsplit(url)
    if not parsed.hostname or parsed.username or parsed.query or parsed.fragment or (
        parsed.scheme != "https" and not (
            parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        )
    ):
        raise ValueError(f"请在 .env 填写 {prefix}_BASE_URL，使用实际服务商的 HTTPS API 根地址。")
    key = _api_key()
    if not key:
        raise ValueError("请配置 ALIYUN_API_KEY。DeepSeek 和千问共用该密钥。")
    return url, key


def configuration_errors(plotting=False):
    errors = []
    for image in ([False, True] if plotting else [False]):
        try:
            model_endpoint(image)
        except ValueError as exc:
            errors.append(str(exc))
    return list(dict.fromkeys(errors))
