"""独占作用域内的单文件配置。只在首次使用时打开，工作线程不访问引擎状态。"""

import asyncio
import json
import locale
import os
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Optional, Union

from .._accounts.credentials import CredentialSnapshot, CredentialStatus, Quota
from .._runtime.exclusive import ConfigTarget
from ..errors import BusinessError
from ..requests import ConnectionOptions, DownloadOptions
from ..views import ConfigView, Notice, OperationResult
from .projection import config_view

_DEFAULTS = dict.fromkeys(("option", "base_url", "username", "cookie", "cred_pool"))
_CONFIRMED_MIRROR = "_kmdr_confirmed_mirror_origin_v1"


@dataclass(frozen=True)
class _DirectConnection(ConnectionOptions):
    """计划已选定直连。普通请求的 proxy=None 则表示沿用当前配置。"""


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("配置中存在重复字段")
    return result


def _decode(raw: bytes) -> dict:
    # 旧版依赖系统默认编码。同一份字节能产生不同 JSON 时，不能按尝试顺序选一个。
    candidates = []
    for codec in dict.fromkeys(("utf-8", "gbk", locale.getpreferredencoding(False))):
        try:
            value = json.loads(raw.decode(codec), object_pairs_hook=_unique_object)
        except (ValueError, LookupError):
            continue
        if not isinstance(value, dict) or (candidates and value != candidates[0]):
            raise ValueError("配置结构错误或编码有歧义")
        candidates.append(value)
    if not candidates:
        raise ValueError("无法解析配置")
    data = candidates[0]
    # 拒绝非 JSON 数值，避免后续写回才发现源文件不可靠。
    json.dumps(data, allow_nan=False)
    for key, kind in (("option", dict), ("base_url", str), ("username", str), ("cookie", dict), ("cred_pool", list)):
        if data.get(key) is not None and not isinstance(data[key], kind):
            raise ValueError("配置字段类型错误")
    return data


def _read(target: ConfigTarget) -> Optional[dict]:
    target.check()
    try:
        raw = target.path.read_bytes()
    except FileNotFoundError:
        return None
    return _decode(raw)


def _write(target: ConfigTarget, payload: bytes) -> None:
    target.check()
    stream = NamedTemporaryFile(dir=target.path.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(payload)
        target.check()
        os.replace(temporary, target.path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _quota(value: dict) -> Quota:
    if not isinstance(value, dict):
        raise ValueError("额度配置无效")
    return Quota(value["reset_day"], value["total"], value["used"], value.get("unsynced_usage", 0), value.get("update_at"))


def _member(value: dict) -> CredentialSnapshot:
    if not isinstance(value, dict) or not isinstance(value.get("username"), str) or not value["username"]:
        raise ValueError("凭证池账号无效")
    return CredentialSnapshot(
        cookies=value["cookies"],
        username=value["username"],
        level=value["level"],
        nickname=value.get("nickname"),
        user_quota=_quota(value["user_quota"]),
        vip_quota=_quota(value["vip_quota"]) if value.get("vip_quota") is not None else None,
        status=CredentialStatus(value.get("status", "active")),
        order=value.get("order", 1),
        note=value.get("note"),
        quota_known=value.get("quota_known", True),
    )


def _record(credential: CredentialSnapshot) -> dict:
    return {
        "username": credential.username,
        "cookies": dict(credential.cookies),
        "level": credential.level,
        "nickname": credential.nickname,
        "user_quota": asdict(credential.user_quota),
        "vip_quota": asdict(credential.vip_quota) if credential.vip_quota else None,
        "status": credential.status.value,
        "order": credential.order,
        "note": credential.note,
        "quota_known": credential.quota_known,
    }


class ConfigStore:
    """保留未涉及的历史字段，只向账号层提供不可变的凭证值。"""

    def __init__(self, target: ConfigTarget, data: Optional[dict]):
        self._target = target
        self._lock = asyncio.Lock()
        self._reset_epoch = object()
        self._closed = False
        self._dirty = data is None
        self._data = data if data is not None else _DEFAULTS.copy()
        self._login = CredentialSnapshot(self._data["cookie"], self._data.get("username")) if self._data.get("cookie") else None
        self._members = tuple(_member(value) for value in self._data.get("cred_pool") or ())

    @classmethod
    async def open(cls, target: ConfigTarget) -> "ConfigStore":
        try:
            store = cls(target, await asyncio.to_thread(_read, target))
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
            store = None
        # 不能把含原始字节、路径或 Cookie 的解析异常附在业务错误上。
        if store is None:
            error = BusinessError(11)
            error.hint = "无法可靠读取配置，请检查文件权限、编码和内容。原配置未覆盖。"
            raise error
        if store._dirty and await store.save():
            raise BusinessError(11)
        return store

    def _check_open(self) -> None:
        if self._closed:
            raise BusinessError(11)

    @property
    def base_url(self) -> str:
        self._check_open()
        return self._data.get("base_url") or "https://kxx.moe"

    @property
    def confirmed_mirror_origin(self) -> Optional[str]:
        """只认可与原始配置地址精确对应的显式确认，不从默认值或旧版探测偏好推断。"""
        self._check_open()
        raw = self._data.get("base_url")
        marker = self._data.get(_CONFIRMED_MIRROR)
        if type(raw) is not str or type(marker) is not str or not marker:
            return None
        from .._site.mirrors import _configured_origin

        return marker if _configured_origin(raw) == marker else None

    def view(self) -> ConfigView:
        return config_view(self.base_url, self._data.get("option") or {})

    def download_number(self, key: str, default: int) -> int:
        """仅在缺键时使用缺省值。显式 null、布尔、字符串等不是整数。"""
        self._check_open()
        if key not in ("num_workers", "retry"):
            raise BusinessError(41)
        value = (self._data.get("option") or {}).get(key, default)
        if type(value) is not int:
            raise BusinessError(41, diagnostic=key)
        return value

    def effective_connection(self, connection: ConnectionOptions) -> ConnectionOptions:
        """只在引擎内部按操作取原始代理，展示用的遮盖文本不参与连接。"""
        self._check_open()
        if isinstance(connection, _DirectConnection):
            return connection
        proxy = connection.proxy
        if proxy is None:
            proxy = (self._data.get("option") or {}).get("proxy")
        if proxy is not None and (type(proxy) is not str or not proxy.strip()):
            raise BusinessError(41, diagnostic="proxy")
        return ConnectionOptions(proxy=proxy, fake_ua=connection.fake_ua)

    def effective_download(self, options: DownloadOptions, *, retry: int) -> DownloadOptions:
        """规划时绑定实际连接与文件选项。重试次数沿用上下文刚校验的结果。"""
        connection = self.effective_connection(options.connection)
        if connection.proxy is None:
            connection = _DirectConnection(fake_ua=connection.fake_ua)
        stored = self._data.get("option") or {}
        dest = options.dest if options.dest is not None else stored.get("dest", ".")
        extension = options.format if options.format is not None else stored.get("format", "epub")
        callback = options.callback if options.callback is not None else stored.get("callback")
        if type(dest) is not str or not dest.strip() or "\x00" in dest:
            raise BusinessError(41, diagnostic="dest")
        if type(extension) is not str or extension not in ("mobi", "epub"):
            raise BusinessError(41, diagnostic="format")
        if callback is not None and type(callback) is not str:
            raise BusinessError(41, diagnostic="callback")
        return replace(options, dest=dest, format=extension, callback=callback, retry=retry, connection=connection)

    async def _set_options(self, value: Optional[dict]) -> OperationResult:
        self._check_open()
        previous = self._data.get("option")
        # JSON 区分 false、0 和 0.0，不能因 Python 的数值相等而吞掉类型修复。
        if previous == value and (value is None or all(type(previous[key]) is type(item) for key, item in value.items())):
            # 同值重交不改变内存；仍在写锁内检查上次保存是否成功，干净时不写文件。
            return OperationResult(False, await self.save())
        self._data = {**self._data, "option": value}
        self._dirty = True
        return OperationResult(True, await self.save())

    async def set_base_url(self, base_url: str) -> OperationResult:
        if type(base_url) is not str or not base_url.strip():
            raise BusinessError(41)
        from .._site.mirrors import _configured_origin

        self._check_open()
        epoch = self._reset_epoch
        origin = _configured_origin(base_url) or None
        async with self._lock:
            self._check_open()
            if epoch is not self._reset_epoch:
                return OperationResult(False)  # 排队时已被后来的清空全部取代。
            changed = self._data.get("base_url") != base_url
            if not changed and origin and self.confirmed_mirror_origin == origin:
                return OperationResult(False, await self._flush_locked())
            # 普通保存可以重试镜像偏好，但绝不能替失败的显式操作补发确认。
            if changed or _CONFIRMED_MIRROR in self._data:
                self._data = {**self._data, "base_url": base_url}
                self._data.pop(_CONFIRMED_MIRROR, None)
                self._dirty = True
            warnings = await self._flush_locked(confirmation=origin)
            confirmed = bool(origin and not warnings and epoch is self._reset_epoch)
            return OperationResult(changed or confirmed, warnings)

    async def update_options(self, changes: dict[str, Union[str, int]]) -> OperationResult:
        self._check_open()
        if not changes:
            return OperationResult(False)
        return await self._set_options({**(self._data.get("option") or {}), **changes})

    async def unset(self, key: str) -> OperationResult:
        self._check_open()
        options = dict(self._data.get("option") or {})
        if key not in options:
            return OperationResult(False)
        del options[key]
        return await self._set_options(options)

    async def clear_options(self) -> OperationResult:
        return await self._set_options(None)

    async def reset(self) -> OperationResult:
        self._check_open()
        self._reset_epoch = object()
        if self._data == _DEFAULTS:
            return OperationResult(False)
        self._login = None
        self._members = ()
        self._data = _DEFAULTS.copy()
        self._dirty = True
        return OperationResult(True, await self.save())

    @property
    def login(self) -> Optional[CredentialSnapshot]:
        self._check_open()
        return self._login

    @property
    def has_login_fields(self) -> bool:
        self._check_open()
        return self._data.get("username") is not None or self._data.get("cookie") is not None

    @property
    def members(self) -> tuple[CredentialSnapshot, ...]:
        self._check_open()
        return self._members

    def stage_login(self, credential: Optional[CredentialSnapshot]) -> None:
        self._check_open()
        self._login = CredentialSnapshot(credential.cookies, credential.username) if credential else None
        self._data = {
            **self._data,
            "username": credential.username if credential else None,
            "cookie": dict(credential.cookies) if credential else None,
        }
        self._dirty = True

    def stage_member(self, index: int, credential: Optional[CredentialSnapshot]) -> None:
        self._check_open()
        # 只改实际指定的记录，尤其不能重写历史占位账号或其他账号的可选字段。
        pool = list(self._data.get("cred_pool") or ())
        members = list(self._members)
        if credential is None:
            del pool[index], members[index]
        elif index == len(pool):
            pool.append(_record(credential))
            members.append(credential)
        else:
            pool[index] = {**pool[index], **_record(credential)}
            members[index] = credential
        self._members = tuple(members)
        self._data = {**self._data, "cred_pool": pool}
        self._dirty = True

    async def save(self) -> tuple[Notice, ...]:
        self._check_open()
        return await self._flush()

    async def _flush(self) -> tuple[Notice, ...]:
        async with self._lock:
            return await self._flush_locked()

    async def _flush_locked(self, *, confirmation: Optional[str] = None) -> tuple[Notice, ...]:
        if not self._dirty and confirmation is None:
            return ()
        epoch = self._reset_epoch
        data = self._data
        record = data if confirmation is None else {**data, _CONFIRMED_MIRROR: confirmation}
        payload = json.dumps(record, ensure_ascii=True, allow_nan=False, indent=4).encode("ascii")
        writing = asyncio.create_task(asyncio.to_thread(_write, self._target, payload))
        cancelled = None
        while not writing.done():
            try:
                await asyncio.shield(writing)
            except asyncio.CancelledError as exc:
                # 写入一旦发出就必须在锁内等到线程返回，再转交取消。
                cancelled = exc
            except (BusinessError, OSError):
                break
        try:
            writing.result()
        except (BusinessError, OSError):
            warnings = (Notice.SAVE_FAILED,)
        else:
            self._dirty = data is not self._data
            # 镜像切换持同一把锁。写入期间只有 reset 能撤销本次确认；不覆盖并发账号及选项变更。
            if confirmation is not None and epoch is self._reset_epoch:
                self._data = {**self._data, _CONFIRMED_MIRROR: confirmation}
            warnings = ()
        if cancelled is not None:
            raise cancelled
        return warnings

    async def aclose(self) -> None:
        if not self._closed:
            self._closed = True
            await self._flush()
