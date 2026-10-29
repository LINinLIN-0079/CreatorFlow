"""服务层统一错误类型。

放在单独模块里，避免 `strategy_service` / `content_service` / `review_service`
互相为了一行异常定义而循环 import。
"""

from __future__ import annotations

__all__ = ["ServiceError"]


class ServiceError(RuntimeError):
    """可以安全显示给用户的服务层错误。

    `message_zh` 是要直接展示给使用者看的中文说明；
    `detail` 只进日志，不进界面（可能含技术细节）。
    """

    def __init__(
        self,
        message_zh: str,
        *,
        error_class: object | None = None,
        detail: str = "",
    ) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh
        self.error_class = error_class
        self.detail = detail
