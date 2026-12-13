"""云盘子系统 —— 工厂函数与公开导出。"""

from .models import (
    CloudProviderId,
    CloudCredential,
    ShareFile,
    ShareInfo,
    DirectLink,
    LoginState,
)
from .errors import (
    CloudError,
    LoginExpiredError,
    LoginFailedError,
    ShareNotFoundError,
    ShareAccessDeniedError,
    DirectLinkExpiredError,
    DirectLinkRateLimited,
    DirectLinkError,
)
from .session import SessionStore, SessionManager
from .tianyi import TianyiCloudProvider
from .baidu import BaiduOpenApiProvider
from .quark import QuarkProvider
from .pan123 import Pan123Provider
from .ctfile import CtfileProvider
from .direct import DirectHttpProvider

PROVIDER_CLASSES = {
    CloudProviderId.TIANYI: TianyiCloudProvider,
    CloudProviderId.BAIDU: BaiduOpenApiProvider,
    CloudProviderId.QUARK: QuarkProvider,
    CloudProviderId.PAN123: Pan123Provider,
    CloudProviderId.CTFILE: CtfileProvider,
    CloudProviderId.DIRECT: DirectHttpProvider,
}


def get_provider(provider_id: CloudProviderId):
    """根据标识返回对应的 CloudProvider 实例。

    Raises:
        ValueError: 不支持的云盘类型
    """
    cls = PROVIDER_CLASSES.get(provider_id)
    if cls is None:
        raise ValueError(f"Unsupported cloud provider: {provider_id}")
    return cls()


__all__ = [
    # 工厂
    "PROVIDER_CLASSES",
    "get_provider",
    # 模型
    "CloudProviderId",
    "CloudCredential",
    "ShareFile",
    "ShareInfo",
    "DirectLink",
    "LoginState",
    # 错误
    "CloudError",
    "LoginExpiredError",
    "LoginFailedError",
    "ShareNotFoundError",
    "ShareAccessDeniedError",
    "DirectLinkExpiredError",
    "DirectLinkRateLimited",
    "DirectLinkError",
    # 会话
    "SessionStore",
    "SessionManager",
    # 提供者
    "TianyiCloudProvider",
    "BaiduOpenApiProvider",
    "QuarkProvider",
    "Pan123Provider",
    "CtfileProvider",
    "DirectHttpProvider",
]
