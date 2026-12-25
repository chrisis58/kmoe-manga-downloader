"""持久化选项的输入规则。连接参数不经过公开展示值回填。"""

import asyncio
import os
from typing import Union

from ..errors import BusinessError

_HINTS = {
    "dest": "请指定已存在且可写的目标目录",
    "num_workers": "并发数必须是正整数",
    "retry": "重试次数必须是非负整数",
    "callback": "回调命令不能为空",
    "proxy": "代理地址不能为空",
    "format": "格式须为 epub 或 mobi",
}


def option_key(key: str) -> str:
    if type(key) is not str or key.strip() not in _HINTS:
        error = BusinessError(41)
        error.hint = "不支持的配置项。可用配置项：" + "、".join(_HINTS)
        raise error
    return key.strip()


def _check_directory(path: str) -> None:
    try:
        directory = os.path.isdir(path)
        if directory and os.access(path, os.W_OK):
            return
    except (OSError, ValueError):
        directory = False
    error = BusinessError(41, diagnostic="dest")
    error.hint = "目标目录不可写" if directory else "目标目录不存在或不是目录"
    raise error


async def option_value(key: str, value: Union[str, int]) -> Union[str, int]:
    if type(value) is str:
        value = value.strip()
    if key in ("num_workers", "retry"):
        if type(value) in (str, int):
            try:
                number = int(value)
            except ValueError:
                number = -1
            if number >= (1 if key == "num_workers" else 0):
                return number
    elif type(value) is str and value:
        if key in ("callback", "proxy"):
            return value
        if key == "format" and value.lower() in ("epub", "mobi"):
            return value.lower()
        if key == "dest":
            await asyncio.to_thread(_check_directory, value)
            return value
    error = BusinessError(41, diagnostic=key)
    error.hint = _HINTS.get(key)
    raise error
