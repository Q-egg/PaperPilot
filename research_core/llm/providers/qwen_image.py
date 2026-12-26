"""Synchronous Qwen image generation. The plotting pipeline consumes PNG base64."""
import base64
from io import BytesIO

import requests
from PIL import Image

from research_core.llm.model_config import IMAGE_MODEL, model_endpoint, setting
from research_core.runtime.billing import image_price, provider_name
from research_core.runtime.reliability import (
    Charge,
    GatewayError,
    call,
    check_http,
    current_scope,
    request_timeout,
    write_identity,
)

SIZES = {
    "1:1": "1024x1024", "1:4": "512x2048", "4:1": "2048x512",
    "2:3": "1024x1536", "3:2": "1536x1024", "3:4": "960x1280",
    "4:3": "1280x960", "4:5": "1024x1280", "5:4": "1280x1024",
    "9:16": "864x1536", "16:9": "1536x864", "21:9": "1792x768",
}


def normalize_png(encoded: str) -> str:
    data = base64.b64decode(encoded.split(",", 1)[-1], validate=True)
    with Image.open(BytesIO(data)) as image:
        if image.width * image.height > 16_777_216:
            raise ValueError("Unexpectedly large image")
        buf = BytesIO()
        image.convert("RGBA" if "A" in image.getbands() else "RGB").save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def generate_image_with_qwen(prompt: str, model_name=IMAGE_MODEL, aspect_ratio="16:9",
                             reference_image: str | None = None) -> str:
    if aspect_ratio not in SIZES:
        if current_scope():
            raise GatewayError("invalid_request")
        raise ValueError(f"Unsupported figure aspect ratio: {aspect_ratio}")
    try:
        url, key = model_endpoint(image=True)
    except ValueError:
        if not current_scope():
            raise
        configured = any(setting(k) for k in ("ALIYUN_API_KEY", "DASHSCOPE_API_KEY", "DEEPSEEK_API_KEY"))
        raise GatewayError("invalid_request" if configured else "authentication") from None
    content = [{"text": prompt}]
    if reference_image:
        content.insert(0, {"image": "data:image/png;base64," + reference_image})
    payload = {
        "model": model_name,
        "input": {"messages": [{"role": "user", "content": content}]},
        "parameters": {
            "n": 1, "size": SIZES[aspect_ratio].replace("x", "*"),
            "response_format": "b64_json", "prompt_extend": False, "watermark": False,
        },
    }

    def invoke():
        response = requests.post(
            url + "/services/aigc/multimodal-generation/generation",
            json=payload, headers={"Authorization": f"Bearer {key}"},
            timeout=(request_timeout(10), request_timeout(240)), allow_redirects=False,
        )
        check_http(response)
        result = response.json()
        for choice in result.get("output", {}).get("choices", []):
            for item in choice["message"]["content"]:
                image = item.get("image", "")
                if image.startswith("data:image/") and ";base64," in image:
                    return normalize_png(image)
        raise ValueError("Qwen Image returned no image. Check model access and b64_json support.")

    if not current_scope():
        try:
            return invoke()
        except requests.RequestException as exc:
            raise RuntimeError(f"Qwen Image: {type(exc).__name__}") from None

    price = image_price(model_name)

    def measure(result):
        if price is not None and isinstance(result, str):
            return Charge(cost=price)
        return None

    # This synchronous endpoint has no receipt lookup for an interrupted POST.
    # The gateway checks the local artifact, then pauses for operator verification.
    return call("image", provider_name(url), "generate", invoke, model=model_name,
                estimated_cost=price, measure=measure, write_key=write_identity(payload))
