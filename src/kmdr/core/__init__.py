"""保留旧导入路径；只取书卷模型时不加载终端、配置和注册表。"""

from importlib import import_module

from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType

from .error import KmdrError, LoginError
from .structure import Credential

_BASES = (
    "AUTHENTICATOR",
    "LISTERS",
    "PICKERS",
    "DOWNLOADER",
    "CONFIGURER",
    "CATALOGERS",
    "SessionManager",
    "Authenticator",
    "Lister",
    "Picker",
    "Configurer",
    "Downloader",
    "Cataloger",
)

_LAZY = {
    **dict.fromkeys(_BASES, ".bases"),
    **dict.fromkeys(("debug", "exception", "info", "log"), ".console"),
    **dict.fromkeys(("argument_parser", "post_init"), ".defaults"),
    **dict.fromkeys(("SESSION_MANAGER", "KmdrSessionManager"), ".session"),
}
__all__ = ("BookInfo", "Credential", "VolInfo", "VolumeType", "KmdrError", "LoginError", *_LAZY)


def __getattr__(name: str):
    if name not in _LAZY:
        raise AttributeError(name)
    value = getattr(import_module(_LAZY[name], __name__), name)
    globals()[name] = value
    return value
