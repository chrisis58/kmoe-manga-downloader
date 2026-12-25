"""持久化选项的输入规则。连接参数不经过公开展示值回填。"""

import asyncio
import os
from typing import Union

from ..errors import BusinessError

_KEYS = frozenset(("dest", "num_workers", "retry", "callback", "proxy", "format"))


def option_key(key: str) -> str:
    if type(key) is not str or key.strip() not in _KEYS:
        raise BusinessError(41)
    return key.strip()


def _writable_directory(path: str) -> bool:
    try:
        return os.path.isdir(path) and os.access(path, os.W_OK)
    except (OSError, ValueError):
        return False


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
        if key == "dest" and await asyncio.to_thread(_writable_directory, value):
            return value
    raise BusinessError(41, diagnostic=key)
