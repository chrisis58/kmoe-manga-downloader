"""无终端依赖的业务契约。

只公开作用域、组件契约及可选实现、本次认证提供者、输入、只读结果及业务错误。
EngineContext、账号/配置存储、凭证快照与预留、网关、连接、调度器、VolumeTask、
ExecutionContext 和进度写入端均属于内部实现，不由前端获取或构造。
"""

from importlib import import_module as _import_module
from typing import TYPE_CHECKING as _TYPE_CHECKING

from ._runtime.context import Component, component
from ._runtime.engine import KmdrEngine
from .access import AccessPolicy, AccessSummary, RestrictedAccess
from .contracts import AccountManager, Authenticator, AuthProvider, Cataloger, Configurer, Downloader, Lister, shared_auth
from .errors import (
    AccountBusyError,
    BusinessError,
    CapacityError,
    CapacityReason,
    ConfigInUseError,
    ErrorInfo,
    InvalidPlanError,
    PathConflictError,
    RecordUnavailableError,
)
from .models import BookDetails, VolumeSelection
from .requests import (
    AccountListRequest,
    AccountRequest,
    AddAccountRequest,
    AuthRequest,
    CatalogRequest,
    ClearRequest,
    ConnectionOptions,
    DownloadOptions,
    ListRequest,
    SetBaseUrlRequest,
    SetOptionsRequest,
    StatusRequest,
    UnsetRequest,
    UpdateAccountRequest,
)
from .views import (
    AccountListResult,
    AccountRef,
    AccountView,
    AuthResult,
    BatchResult,
    BatchSnapshot,
    BatchState,
    BatchSummary,
    CatalogPage,
    ConfigView,
    DownloadPlan,
    DownloadPlanView,
    Notice,
    OperationResult,
    QuotaCheck,
    QuotaView,
    SkipReason,
    SubmissionResult,
    Verification,
    VolumeResult,
    VolumeState,
    VolumeTaskSnapshot,
)

if _TYPE_CHECKING:
    from ._accounts.manager import DefaultAccountManager
    from ._config.manager import DefaultConfigurer
    from ._config.service import ServiceCredentials, ServiceToken
    from ._downloads.failover import FailoverDownloader
    from ._downloads.strategies import DirectDownloader, FailoverDirectDownloader, FailoverReferViaDownloader, ReferViaDownloader
    from ._site.queries import CachedAuthenticator, DefaultAuthenticator, DefaultCataloger, DefaultLister

_IMPLEMENTATIONS = {
    "DefaultAccountManager": "._accounts.manager",
    "DefaultConfigurer": "._config.manager",
    "ServiceCredentials": "._config.service",
    "ServiceToken": "._config.service",
    "FailoverDownloader": "._downloads.failover",
    **dict.fromkeys(("DirectDownloader", "FailoverDirectDownloader", "FailoverReferViaDownloader", "ReferViaDownloader"), "._downloads.strategies"),
    **dict.fromkeys(("DefaultAuthenticator", "CachedAuthenticator", "DefaultCataloger", "DefaultLister"), "._site.queries"),
}


def __getattr__(name: str):
    """只按明确列出的名称导入实现类；实例仍由当前作用域创建。"""
    if name not in _IMPLEMENTATIONS:
        raise AttributeError(name)
    implementation = getattr(_import_module(_IMPLEMENTATIONS[name], __name__), name)
    globals()[name] = implementation
    return implementation


def __dir__():
    return sorted(set(globals()).union(_IMPLEMENTATIONS))


__all__ = (
    "AccessPolicy",
    "AccessSummary",
    "AccountBusyError",
    "AccountListRequest",
    "AccountListResult",
    "AccountManager",
    "AccountRef",
    "AccountRequest",
    "AccountView",
    "AddAccountRequest",
    "Authenticator",
    "AuthProvider",
    "AuthRequest",
    "AuthResult",
    "BatchResult",
    "BatchSnapshot",
    "BatchState",
    "BatchSummary",
    "BookDetails",
    "BusinessError",
    "CachedAuthenticator",
    "CapacityError",
    "CapacityReason",
    "Cataloger",
    "CatalogPage",
    "CatalogRequest",
    "ClearRequest",
    "Component",
    "ConfigInUseError",
    "Configurer",
    "ConfigView",
    "ConnectionOptions",
    "DefaultAccountManager",
    "DefaultAuthenticator",
    "DefaultCataloger",
    "DefaultConfigurer",
    "DefaultLister",
    "DirectDownloader",
    "Downloader",
    "DownloadOptions",
    "DownloadPlan",
    "DownloadPlanView",
    "ErrorInfo",
    "FailoverDirectDownloader",
    "FailoverDownloader",
    "FailoverReferViaDownloader",
    "InvalidPlanError",
    "KmdrEngine",
    "Lister",
    "ListRequest",
    "Notice",
    "OperationResult",
    "PathConflictError",
    "QuotaCheck",
    "QuotaView",
    "RecordUnavailableError",
    "ReferViaDownloader",
    "RestrictedAccess",
    "ServiceCredentials",
    "ServiceToken",
    "SetBaseUrlRequest",
    "SetOptionsRequest",
    "SkipReason",
    "StatusRequest",
    "SubmissionResult",
    "UnsetRequest",
    "UpdateAccountRequest",
    "Verification",
    "VolumeResult",
    "VolumeSelection",
    "VolumeState",
    "VolumeTaskSnapshot",
    "component",
    "shared_auth",
)
