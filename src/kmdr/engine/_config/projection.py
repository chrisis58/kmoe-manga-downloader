"""只输出允许展示的设置，不透传代理凭证或回调命令。"""

from collections.abc import Mapping

from .._site.urls import public_origin
from ..views import ConfigView


def config_view(base_url: str, options: Mapping) -> ConfigView:
    def option(key, expected):
        value = options.get(key)
        return value if type(value) is expected else None

    return ConfigView(
        base_url=public_origin(base_url),
        dest=option("dest", str),
        format=option("format", str),
        retry=option("retry", int),
        num_workers=option("num_workers", int),
        proxy_display="已设置" if options.get("proxy") else None,
        callback_configured=bool(options.get("callback")),
    )
