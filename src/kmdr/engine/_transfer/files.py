"""传输写入路径：偏移为有效文件长度，不按网络流量累加。"""

import asyncio
import logging
import os
import re
import shutil
import zlib
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Optional
from uuid import uuid4

import aiofiles
from aiohttp import ClientError, ClientPayloadError, ClientResponseError

from .._scheduling.execution import ProgressReporter
from .._scheduling.progress import Phase
from .._site.gateway import _TRANSIENT_HTTP, query_retry_budget
from ..errors import BusinessError
from ..views import Notice
from .request import FileRequest

if TYPE_CHECKING:
    from .root import RestrictedRoot

_Root = Optional["RestrictedRoot"]
_RANGE = re.compile(r"bytes +([0-9]{1,20})-([0-9]{1,20})/([0-9]{1,20}|\*)", re.IGNORECASE)
_Feedback = Callable[[str, int], None]


class RangeNotSupportedError(Exception):
    """已收到成功响应，但不具备分片条件。"""


class TransferProgress:
    def __init__(self, report: Optional[ProgressReporter], feedback: Optional[_Feedback] = None):
        self.report = report
        self._feedback = feedback
        self.completed = 0
        self.total: Optional[int] = None

    def feedback(self, event: str, value: int) -> None:
        if self._feedback is not None:
            self._feedback(event, value)

    def retry(self, remaining: int) -> None:
        # 剩余次数包含即将开始的这一次；初次请求和预算耗尽均不计为重试。
        self.feedback("retry", remaining)
        self.phase(Phase.RETRYING)

    def phase(self, phase: Phase) -> None:
        if self.report is not None:
            self.report(phase.value, self.completed, self.total)

    def start(self, offset: int, total: Optional[int]) -> None:
        self.completed = offset
        self.total = total
        self.phase(Phase.DOWNLOADING)

    def advance(self, size: int) -> None:
        self.completed += size
        self.phase(Phase.DOWNLOADING)


class PartProgress(TransferProgress):
    """按分片起点替换有效长度，重试时重新对齐磁盘，不重复累加。"""

    def __init__(self, report: Optional[ProgressReporter], total: int, feedback: Optional[_Feedback] = None):
        super().__init__(report, feedback)
        self.total = total
        self.offsets: dict[int, int] = {}

    def align(self, start: int, length: int, capacity: int) -> None:
        valid = length if 0 <= length <= capacity else 0
        self.completed += valid - self.offsets.get(start, 0)
        self.offsets[start] = valid


async def _file_io(operation, *, cancelling: bool = False, action: str = "文件读写", settle: bool = False):
    """等执行器实际退出。若外层正在传播取消，则保留外层异常，不用清理故障或再次取消替换它。"""
    pending = asyncio.ensure_future(operation)
    cancelled = None
    while not pending.done():
        try:
            await asyncio.shield(pending)
        except asyncio.CancelledError as exc:
            if cancelled is None:
                cancelled = exc
        except Exception:
            # 下面统一取结果，先判定是否有优先传播的取消。
            break
    # 发布已经提交给线程后以其实际结果为准，不再由外部取消覆盖。
    if settle or (not cancelling and cancelled is None):
        return pending.result()
    if not pending.cancelled():
        error = pending.exception()
        if error is not None:
            reason = "权限不足" if isinstance(error, PermissionError) else "操作失败"
            logging.getLogger(__name__).warning("取消时清理文件：%s，%s", action, reason)
    if not cancelling and cancelled is not None:
        raise cancelled


async def target_exists(path: str, root: _Root) -> bool:
    """接收后每次等待结束都重新核对，不把边界不明的文件判为可跳过。"""
    try:
        return await _file_io(asyncio.to_thread(root.exists if root is not None else os.path.exists, path))
    except OSError:
        raise BusinessError(51, diagnostic="FILE_IO_FAILED") from None


async def _gzip_chunks(content, block_size: int):
    """每个成员独立核对 gzip 头、CRC 和原长；限制每次解码的输出量。"""
    decoder = None
    async for data in content.iter_chunked(block_size):
        while data:
            if decoder is None or decoder.eof:
                decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
            try:
                chunk = decoder.decompress(data, block_size)
            except zlib.error as exc:
                raise ClientPayloadError("gzip 成员校验失败") from exc
            # 到达成员末尾后，余下内容必须也是完整成员，不能忽略尾部。
            data = decoder.unused_data if decoder.eof else decoder.unconsumed_tail
            if chunk:
                yield chunk
    if decoder is None or not decoder.eof:
        raise ClientPayloadError("gzip 响应不完整")


async def write_response(
    content,
    path: str,
    offset: int,
    block_size: int,
    advance: Callable[[int], None],
    *,
    expected: Optional[int] = None,
    gzip_encoded: bool = False,
    root: _Root = None,
) -> None:
    """普通流直接续传；gzip 独占暂存，所有成员校验通过且文件关闭后才替换普通断点。"""
    output = None
    cancelling = False
    target = os.path.join(os.path.dirname(path), f".kmdr-{uuid4().hex}.tmp") if gzip_encoded else path
    mode = "xb" if gzip_encoded else ("ab" if offset else "wb")
    fs = root if root is not None else os

    async def open_output():
        # 在受保护的操作内接管句柄，即使等待打开时被取消也能在 finally 关闭。
        nonlocal output
        output = await asyncio.to_thread(root.open, target, mode) if root is not None else await aiofiles.open(target, mode)

    try:
        try:
            await _file_io(open_output())
            chunks = _gzip_chunks(content, block_size) if gzip_encoded else content.iter_chunked(block_size)
            async for chunk in chunks:
                if not chunk:
                    continue
                if expected is not None and len(chunk) > expected:
                    raise ClientPayloadError("响应体超出声明范围")
                written = await _file_io(asyncio.to_thread(output.write, chunk) if root is not None else output.write(chunk))
                if written != len(chunk):
                    raise OSError("未能写入完整数据块")
                advance(written)
                if expected is not None:
                    expected -= written
            if expected:
                raise ClientPayloadError("响应体未达到声明长度")
        except asyncio.CancelledError:
            cancelling = True
            raise
        finally:
            if output is not None:
                close = asyncio.to_thread(output.close) if root is not None else output.close()
                await _file_io(close, cancelling=cancelling, action="关闭文件")
        if gzip_encoded:
            await _file_io(asyncio.to_thread(fs.replace, target, path))
    except BaseException as failure:
        if gzip_encoded and output is not None:
            with suppress(FileNotFoundError):
                await _file_io(asyncio.to_thread(fs.remove, target), cancelling=isinstance(failure, asyncio.CancelledError), action="删除暂存")
        raise


def _encoding(response) -> str:
    values = [value.lower() for key, value in response.headers.items() if key.lower() == "content-encoding"]
    return ",".join(values) if values else "identity"


def _stream_range(response, offset: int) -> tuple[int, Optional[int], Optional[int]]:
    """返回写入偏移、文件总量、正文长度；编码后的线长不等于原始文件大小。"""
    length = response.headers.get("Content-Length", response.headers.get("content-length"))
    if length is not None and not re.fullmatch(r"[0-9]+", length):
        raise ClientPayloadError("响应长度无效")
    size = int(length) if length is not None else None
    value = response.headers.get("Content-Range", response.headers.get("content-range"))
    status = getattr(response, "status", None)
    encoding = _encoding(response)
    if encoding != "identity":
        if status == 200 and value is None and encoding == "gzip":
            return 0, None, None
        raise ClientPayloadError("无法确认编码响应的文件范围")
    if status is None and not offset and value is None:
        return 0, size, size
    if status == 200 and value is None:
        # 服务器忽略 Range 时覆盖断点，不能追加完整文件。
        return 0, size, size
    match = _RANGE.fullmatch(value or "")
    if status != 206 or not offset or not match:
        raise ClientPayloadError("未收到可信的单流响应范围")
    start, end = int(match[1]), int(match[2])
    total = None if match[3] == "*" else int(match[3])
    if start != offset or end < start or (total is not None and end + 1 != total):
        raise ClientPayloadError("续传范围与文件偏移或总量不符")
    expected = end - start + 1
    if size is not None and size != expected:
        raise ClientPayloadError("续传范围与响应长度不符")
    return start, total, expected


def _length(path: str, root: _Root) -> int:
    try:
        return root.size(path) if root is not None else os.path.getsize(path)
    except FileNotFoundError:
        return 0


async def _stream(request: FileRequest, path: str, meter: TransferProgress, resumable: bool, retries: int, root: _Root) -> None:
    block_size = 8192
    for attempt in range(retries + 1):
        offset = await _file_io(asyncio.to_thread(_length, path, root)) if resumable else 0
        gzip_encoded = False
        try:
            async with request.open(f"bytes={offset}-" if offset else None) as response:
                offset, total, expected = _stream_range(response, offset)
                gzip_encoded = _encoding(response) == "gzip"
                meter.start(offset, total)
                await write_response(
                    response.content, path, offset, block_size, meter.advance, expected=expected, gzip_encoded=gzip_encoded, root=root
                )
            return
        except (ClientError, asyncio.TimeoutError, OSError) as error:
            if attempt == retries:
                raise
            if isinstance(error, ClientPayloadError):
                block_size = max(int(block_size * 0.75), 2048)
        if not resumable or gzip_encoded:
            meter.completed = 0
        meter.retry(retries - attempt)
        await asyncio.sleep(3)


async def _probe(request: FileRequest) -> int:
    """仅成功但不支持范围才允许回退，探测不消耗分片重试预算。"""
    budget = query_retry_budget()
    while True:
        try:
            async with request.open("bytes=0-0") as response:
                match = _RANGE.fullmatch(response.headers.get("Content-Range", ""))
                if response.status != 206 or _encoding(response) != "identity" or not match or match.group(1, 2) != ("0", "0"):
                    raise RangeNotSupportedError
                if match[3] == "*" or not int(match[3]):
                    raise RangeNotSupportedError
                return int(match[3])
        except (ClientError, asyncio.TimeoutError) as exc:
            if isinstance(exc, ClientResponseError) and exc.status not in _TRANSIENT_HTTP:
                raise
            delay = next(budget, None)
            if delay is None:
                raise
        await asyncio.sleep(delay)


def determine_chunk_size(file_size: int) -> int:
    """沿用 1.x 的 10 MiB 基准、20% 尾块阈值和 100 片上限。"""
    base = 10 * 1024 * 1024
    if file_size <= base * 1.2:
        return file_size
    count = (file_size + base - 1) // base
    if count > 100:
        return (file_size + 99) // 100
    if file_size - base * (count - 1) < base // 5:
        return (file_size + count - 2) // (count - 1)
    return base


@dataclass(frozen=True)
class _Part:
    path: str
    start: int
    size: int
    number: int
    root: _Root

    def length(self) -> int:
        return _length(self.path, self.root)


def _check_part_range(response, start: int, end: int, total: int) -> None:
    # 等长正文也可能是另一片。必须在追加到旧断点前验证实际范围。
    ranges = [value for key, value in response.headers.items() if key.lower() == "content-range"]
    match = _RANGE.fullmatch(ranges[0]) if len(ranges) == 1 else None
    if not match or (int(match[1]), int(match[2])) != (start, end):
        raise ClientPayloadError("分片响应范围与请求不符")
    if match[3] != "*" and int(match[3]) != total:
        raise ClientPayloadError("分片响应总长与探测不符")


def _recover_part(part: _Part, initial: int) -> int:
    # 中途断流保留可续传的短片；失败时恰好写满的文件不能在重试或重启时冒充已完成断点。
    length = part.length()
    if length == part.size:
        fs = part.root if part.root is not None else os
        fs.truncate(part.path, initial)
        return initial
    return length


async def _part(request: FileRequest, part: _Part, meter: PartProgress, retries: int) -> None:
    def advance(size: int) -> None:
        nonlocal offset
        offset += size
        meter.align(part.start, offset, part.size)
        meter.phase(Phase.DOWNLOADING)

    for attempt in range(retries + 1):
        offset = await _file_io(asyncio.to_thread(part.length))
        meter.align(part.start, offset, part.size)
        if offset >= part.size:
            return  # 超长的旧断点留待统一校验报错，不能擅自截短或误合并。
        initial = offset
        writing = False
        try:
            start, end = part.start + offset, part.start + part.size - 1
            async with request.open(f"bytes={start}-{end}") as response:
                if response.status != 206 or _encoding(response) != "identity":
                    raise RangeNotSupportedError
                _check_part_range(response, start, end, meter.total)
                writing = True
                await write_response(response.content, part.path, offset, 8192, advance, expected=part.size - offset, root=part.root)
        except (ClientError, asyncio.TimeoutError, OSError):
            # 主动取消不代表数据损坏，仍按原规则保留阻塞写入已经完成的断点。
            if writing:
                restored = await _file_io(asyncio.to_thread(_recover_part, part, initial))
                if restored != offset:
                    meter.align(part.start, restored, part.size)
                    meter.phase(Phase.DOWNLOADING)
            if attempt == retries:
                break
        else:
            # 本次成功写满并关闭文件才算完成；不把已有完整断点算作新下载的分片。
            meter.feedback("part", part.number)
            return
        meter.retry(retries - attempt)
        await asyncio.sleep(3)
    raise BusinessError(51, diagnostic="PART_REQUEST_FAILED")


def _merge(parts: tuple[_Part, ...], output: str, root: _Root) -> None:
    if any(part.length() != part.size for part in parts):
        raise BusinessError(51, diagnostic="PART_SIZE_MISMATCH")
    open_file = root.open if root is not None else open
    with open_file(output, "wb") as target:
        for part in parts:
            with open_file(part.path, "rb") as source:
                shutil.copyfileobj(source, target)


async def _parts(request: FileRequest, parts: tuple[_Part, ...], meter: PartProgress, retries: int) -> None:
    lengths = await _file_io(asyncio.to_thread(lambda: [part.length() for part in parts]))
    for part, length in zip(parts, lengths):
        meter.align(part.start, length, part.size)
    meter.phase(Phase.DOWNLOADING)
    workers = []
    try:
        for part in parts:
            coro = _part(request, part, meter, retries)
            try:
                workers.append(asyncio.create_task(coro))
            except BaseException:
                coro.close()
                raise
        await asyncio.gather(*workers)
    except BaseException as error:
        # gather 在首个失败时不负责收回同伴。退出前必须等到所有文件句柄真正关闭。
        for worker in workers:
            worker.cancel()
        fallback = isinstance(error, RangeNotSupportedError)
        results = await _file_io(asyncio.gather(*workers, return_exceptions=True), settle=not fallback)
        if fallback:
            # 仅不支持范围才允许回退。忽略收尾取消，但不能吞掉并发分片的来源或文件访问拒绝。
            for result in results:
                if isinstance(result, Exception) and not isinstance(result, RangeNotSupportedError):
                    raise result from None
        raise


def _remove_parts(parts: tuple[_Part, ...]) -> None:
    for part in parts:
        try:
            fs = part.root if part.root is not None else os
            fs.remove(part.path)
        except FileNotFoundError:
            pass
        except OSError:
            logging.getLogger(__name__).warning("下载已完成，但清理分片失败")


async def download_file(
    request: FileRequest,
    target: str,
    *,
    retry_times: int = 3,
    multipart: bool = False,
    resumable: bool = True,
    callback: Optional[Callable[[], None]] = None,
    report: Optional[ProgressReporter] = None,
    feedback: Optional[_Feedback] = None,
    root: _Root = None,
) -> Optional[tuple[Notice, ...]]:
    """返回本次发布警告，None 表示跳过。回退仍由同一出口发布和回调。"""
    if await target_exists(target, root):
        return None
    directory = os.path.dirname(target) or "."
    if root is None:
        await _file_io(asyncio.to_thread(os.makedirs, directory, exist_ok=True))
    else:
        await _file_io(asyncio.to_thread(root.makedirs, directory))
    meter = TransferProgress(report, feedback)
    meter.phase(Phase.WAITING)
    parts = ()
    if multipart:
        try:
            total = await _probe(request)
            size = determine_chunk_size(file_size=total)
            parts = tuple(
                _Part(f"{target}.mp.{i:03d}.downloading", start, min(size, total - start), i, root)
                for i, start in enumerate(range(0, total, size), 1)
            )
            meter = PartProgress(report, total, feedback)
            await _parts(request, parts, meter, retry_times)
        except RangeNotSupportedError:
            # 不清理仍可续传的分片，直到本次单流真正发布成功。
            meter = TransferProgress(report, feedback)
            meter.feedback("fallback", 0)
            meter.phase(Phase.FALLBACK)
            meter.phase(Phase.WAITING)
            resumable = multipart = False

    if multipart:
        temporary = target + ".mp.downloading"
        meter.phase(Phase.MERGING)
        await _file_io(asyncio.to_thread(_merge, parts, temporary, root))
    else:
        temporary = target + ".downloading"
        await _stream(request, temporary, meter, resumable, retry_times, root)

    meter.phase(Phase.PUBLISHING)
    await asyncio.sleep(0)  # 在提交不可中止的重命名前接收已经发出的取消。
    fs = root if root is not None else os
    rename = asyncio.get_running_loop().run_in_executor(None, fs.rename, temporary, target)
    await _file_io(rename, settle=True)
    if parts:
        await _file_io(asyncio.to_thread(_remove_parts, parts), settle=True)
    if callback is not None:
        try:
            await _file_io(asyncio.to_thread(callback), settle=True)
        except Exception:
            return (Notice.CALLBACK_FAILED,)
    return ()
