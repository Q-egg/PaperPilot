"""Public errors deliberately exclude upstream request bodies."""

import math

_MESSAGES = {
    "cancelled": "任务已取消，已停止后续调用。",
    "deadline": "节点或任务时间已用尽，请检查超时配置后继续。",
    "budget": "可用费用不足或缺少模型单价，请检查预算与单价。",
    "uncertain_write": "写入结果未确认，已暂停重发。请核对服务商记录和本地回执。",
    "authentication": "鉴权失败，请检查密钥、地域和模型权限。",
    "invalid_request": "参数或配置无效，请核对输入、接口及模型设置。",
    "throttled": "调用受限，请稍后重试。",
    "circuit_open": "依赖熔断中，请等待冷却和探测。",
    "timeout": "依赖调用超时，请检查服务状态。",
    "unavailable": "外部服务暂不可用，已保留进度。",
    "invalid_response": "返回内容未通过格式校验，请检查服务输出。",
    "invalid_output": "模型返回内容未通过结构或约束校验。",
    "forbidden": "当前工具无访问此资源的权限，请核对授权范围。",
}


class GatewayError(RuntimeError):
    """No raw upstream exception, body, or credentials in public errors."""

    def __init__(self, code: str, retry_after: float | None = None, *, http_status=None):
        if type(retry_after) not in (int, float) or not math.isfinite(retry_after) or retry_after < 0:
            retry_after = None
        self.http_status = http_status if type(http_status) is int and 100 <= http_status < 600 else None
        self.code = code if code in _MESSAGES else "invalid_response"
        self.retry_after = retry_after
        delay = f"预计 {math.ceil(retry_after)} 秒后可重试。" if retry_after else ""
        super().__init__(_MESSAGES[self.code] + delay)
