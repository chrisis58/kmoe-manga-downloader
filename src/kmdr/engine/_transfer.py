"""传输写入路径：偏移为有效文件长度，不按网络流量累加。"""

import asyncio
import logging
import os
import zlib
from contextlib import suppress
from typing import Callable, Optional
from uuid import uuid4

import aiofiles
from aiohttp import ClientPayloadError

from ._execution import ProgressReporter
from ._progress import Phase


class TransferProgress:
    def __init__(self, report: Optional[ProgressReporter]):
        self.report = report
        self.completed = 0
        self.total: Optional[int] = None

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

    def __init__(self, report: Optional[ProgressReporter], total: int):
        super().__init__(report)
        self.total = total
        self.offsets: dict[int, int] = {}

    def align(self, start: int, length: int, capacity: int) -> None:
        valid = length if 0 <= length <= capacity else 0
        self.completed += valid - self.offsets.get(start, 0)
        self.offsets[start] = valid


async def _file_io(operation, *, cancelling: bool = False, action: str = "文件读写"):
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
    if not cancelling and cancelled is None:
        return pending.result()
    if not pending.cancelled():
        error = pending.exception()
        if error is not None:
            reason = "权限不足" if isinstance(error, PermissionError) else "操作失败"
            logging.getLogger(__name__).warning("取消时清理文件：%s，%s", action, reason)
    if not cancelling and cancelled is not None:
        raise cancelled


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
    content, path: str, offset: int, block_size: int, advance: Callable[[int], None], *, expected: Optional[int] = None, gzip_encoded: bool = False
) -> None:
    """普通流直接续传；gzip 独占暂存，所有成员校验通过且文件关闭后才替换普通断点。"""
    output = None
    cancelling = False
    target = os.path.join(os.path.dirname(path), f".kmdr-{uuid4().hex}.tmp") if gzip_encoded else path
    mode = "xb" if gzip_encoded else ("ab" if offset else "wb")

    async def open_output():
        # 在受保护的操作内接管句柄，即使等待打开时被取消也能在 finally 关闭。
        nonlocal output
        output = await aiofiles.open(target, mode)

    try:
        try:
            await _file_io(open_output())
            chunks = _gzip_chunks(content, block_size) if gzip_encoded else content.iter_chunked(block_size)
            async for chunk in chunks:
                if not chunk:
                    continue
                if expected is not None and len(chunk) > expected:
                    raise ClientPayloadError("响应体超出声明范围")
                written = await _file_io(output.write(chunk))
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
                await _file_io(output.close(), cancelling=cancelling, action="关闭文件")
        if gzip_encoded:
            await _file_io(asyncio.to_thread(os.replace, target, path))
    except BaseException as failure:
        if gzip_encoded and output is not None:
            with suppress(FileNotFoundError):
                await _file_io(asyncio.to_thread(os.remove, target), cancelling=isinstance(failure, asyncio.CancelledError), action="删除暂存")
        raise
