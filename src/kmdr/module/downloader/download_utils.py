import asyncio
import math
import os
import re
import shutil
from collections.abc import Awaitable
from typing import Callable, Optional, Union

import aiofiles.os as aio_os
import aiohttp
from aiohttp.client_exceptions import ClientPayloadError
from rich.progress import Progress
from typing_extensions import deprecated

from kmdr.core.console import debug, info, is_interactive, log
from kmdr.core.error import QuotaExceededError, RangeNotSupportedError
from kmdr.core.utils import async_retry, sanitize_headers
from kmdr.engine._execution import ProgressReporter
from kmdr.engine._progress import Phase
from kmdr.engine._transfer import PartProgress, TransferProgress, write_response

from .misc import STATUS, StateManager

CONTENT_RANGE_PATTERN = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", re.IGNORECASE)
"""用于解析 Content-Range 头的正则表达式模式。"""

BLOCK_SIZE_REDUCTION_FACTOR = 0.75
MIN_BLOCK_SIZE = 2048
EMIT_SIZE_INTERVAL = 10 * 1024 * 1024  # 10MB

_HEAD_SEMAPHORE_VALUE = 3
_HEAD_SEMAPHORE: Optional[asyncio.Semaphore] = None
"""定义的用于 HEAD 请求的信号量，限制并发数量以避免触发服务器限流。"""


def _run_callback(callback: Callable) -> None:
    """下载后回调失败不改变已完成的下载结果。"""
    try:
        callback()
    except Exception as e:
        info(f"[yellow]下载已完成，但回调执行失败：{e}[/yellow]")


def _get_head_request_semaphore() -> asyncio.Semaphore:
    """惰性初始化 HEAD 请求信号量。"""
    global _HEAD_SEMAPHORE

    if _HEAD_SEMAPHORE is None:
        _HEAD_SEMAPHORE = asyncio.Semaphore(_HEAD_SEMAPHORE_VALUE)
    return _HEAD_SEMAPHORE


def _file_headers(headers: dict) -> dict:
    """仅文件请求优先使用原始表示，避免改变调用方或共享会话。"""
    result = {key: value for key, value in headers.items() if key.lower() != "accept-encoding"}
    result["Accept-Encoding"] = "identity"
    return result


def _content_encoding(response: aiohttp.ClientResponse) -> str:
    values = [value.lower() for key, value in response.headers.items() if key.lower() == "content-encoding"]
    return ",".join(values) if values else "identity"


def _stream_range(response: aiohttp.ClientResponse, offset: int, *, requested_range: bool) -> tuple[int, Optional[int], Optional[int]]:
    """返回写入偏移、文件总量、响应体长度。后两者在范围总量未知时不同。"""
    length = response.headers.get("Content-Length", response.headers.get("content-length"))
    if length is not None and not re.fullmatch(r"[0-9]+", length):
        raise ClientPayloadError("响应长度无效")
    size = int(length) if length is not None else None
    value = response.headers.get("Content-Range", response.headers.get("content-range"))
    status = getattr(response, "status", None)
    encoding = _content_encoding(response)
    if encoding != "identity":
        # 只接收能逐成员验证完整性的 gzip 整流。线长和编码偏移均不能用于解码文件。
        if status == 200 and value is None and encoding == "gzip":
            return 0, None, None
        raise ClientPayloadError("无法确认编码响应的文件范围")
    if not isinstance(status, int):
        # 旧响应适配器可能只提供 raise_for_status；仅普通完整请求允许缺少状态。
        if not isinstance(status, (str, bytes, float)) and not requested_range and offset == 0 and value is None:
            return 0, size, size
        raise ClientPayloadError("无法确认范围请求的响应状态")
    if status == 200 and value is None:
        # 服务器忽略 Range，正文是完整文件，必须覆盖而非追加。
        return 0, size, size
    match = CONTENT_RANGE_PATTERN.fullmatch(value or "")
    if status != 206 or not requested_range or not offset or not match:
        raise ClientPayloadError("未收到可信的单流响应范围")
    start, end = int(match[1]), int(match[2])
    total = None if match[3] == "*" else int(match[3])
    if start != offset or end < start or (total is not None and end + 1 != total):
        raise ClientPayloadError("续传范围与文件偏移或总量不符")
    expected = end - start + 1
    if size is not None and size != expected:
        raise ClientPayloadError("续传范围与响应长度不符")
    return start, total, expected


async def download_file(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    progress: Optional[Progress],
    url: Union[str, Callable[[], str], Callable[[], Awaitable[str]]],
    dest_path: str,
    filename: str,
    retry_times: int = 3,
    cookies: Optional[dict] = None,
    headers: Optional[dict] = None,
    callback: Optional[Callable] = None,
    task_id=None,
    resumable: bool = True,
    quota_deduct_callback: Optional[Callable[[bool], None]] = None,
    progress_callback: Optional[Callable[..., None]] = None,
    *,
    report: Optional[ProgressReporter] = None,
):
    """
    下载文件

    :param session: aiohttp.ClientSession 对象
    :param semaphore: 控制并发的信号量
    :param progress: 进度条对象
    :param url: 下载链接或者其 Supplier
    :param dest_path: 目标路径
    :param filename: 文件名
    :param retry_times: 重试次数
    :param headers: 请求头
    :param callback: 下载完成后的回调函数
    :param task_id: 进度条任务 ID，如果已经存在则更新该任务
    :param resumable: 是否启用断点续传
    :param quota_deduct_callback: 流量配额扣减回调函数,参数为是否实际扣减
    :param progress_callback: 进度回调函数
    """
    if headers is None:
        headers = {}

    file_path = os.path.join(dest_path, filename)
    filename_downloading = f"{file_path}.downloading"

    if not await aio_os.path.exists(dest_path):
        await aio_os.makedirs(dest_path, exist_ok=True)

    if await aio_os.path.exists(file_path):
        if progress is not None:
            info(f"[yellow]{filename} 已经存在[/yellow]")
        quota_deduct_callback(False) if quota_deduct_callback else None
        if progress_callback:
            progress_callback(status="skipped")
        return

    if progress is not None:
        log("开始下载文件:", filename, "到路径:", dest_path)
    meter = TransferProgress(report)
    meter.phase(Phase.WAITING)

    block_size = 8192
    attempts_left = retry_times + 1
    last_emit_size = 0

    def advance(size: int) -> None:
        nonlocal last_emit_size
        meter.advance(size)
        if progress is not None:
            progress.update(task_id, advance=size)
            if meter.total and meter.completed - last_emit_size > EMIT_SIZE_INTERVAL and not is_interactive():
                percentage = round(meter.completed / meter.total * 100, 1)
                if progress_callback:
                    progress_callback(status="downloading", percentage=percentage)
                log(filename, "下载进度:", percentage, "%")
                last_emit_size = meter.completed

    if progress_callback:
        progress_callback(status="downloading")

    while attempts_left > 0:
        attempts_left -= 1

        resume_from = (await aio_os.stat(filename_downloading)).st_size if resumable and await aio_os.path.exists(filename_downloading) else 0

        gzip_encoded = False
        attempt_headers = _file_headers(headers)
        if resume_from > 0:
            attempt_headers["Range"] = f"bytes={resume_from}-"

        try:
            async with semaphore:
                url = await fetch_url(url)  # 对 url 重新赋值，以对其结果进行缓存
                async with session.get(url=url, headers=attempt_headers, cookies=cookies, auto_decompress=False) as r:
                    r.raise_for_status()
                    quota_deduct_callback(True) if quota_deduct_callback else None

                    resume_from, total, expected = _stream_range(
                        r, resume_from, requested_range=any(key.lower() == "range" for key in attempt_headers)
                    )
                    gzip_encoded = _content_encoding(r) == "gzip"
                    meter.start(resume_from, total)
                    last_emit_size = min(last_emit_size, resume_from)
                    total_size_in_bytes = meter.total or 0

                    if progress is not None and task_id is None:
                        task_id = progress.add_task(
                            "download",
                            filename=filename,
                            total=total_size_in_bytes,
                            completed=resume_from,
                            status=STATUS.DOWNLOADING.value,
                        )
                    elif progress is not None:
                        progress.update(
                            task_id,
                            total=total_size_in_bytes,
                            completed=resume_from,
                            status=STATUS.DOWNLOADING.value,
                        )

                    await write_response(
                        r.content, filename_downloading, resume_from, block_size, advance, expected=expected, gzip_encoded=gzip_encoded
                    )

            meter.phase(Phase.PUBLISHING)
            await aio_os.rename(filename_downloading, file_path)
            break

        except (asyncio.CancelledError, KeyboardInterrupt):
            # 如果任务被取消，更新状态为已取消
            if progress is not None and task_id is not None:
                progress.update(task_id, status=STATUS.CANCELLED.value)
            raise

        except QuotaExceededError as e:
            # 如果是配额用尽错误，直接抛出，不进行重试
            raise e

        except Exception as e:
            if attempts_left > 0:
                if not resumable or gzip_encoded:
                    meter.completed = 0
                meter.phase(Phase.RETRYING)
                if progress is not None:
                    log("正在重试... 剩余重试次数:", attempts_left)
                if progress is not None and task_id is not None:
                    progress.update(task_id, status=STATUS.RETRYING.value)
                if isinstance(e, ClientPayloadError):
                    new_block_size = max(int(block_size * BLOCK_SIZE_REDUCTION_FACTOR), MIN_BLOCK_SIZE)
                    if new_block_size < block_size:
                        block_size = new_block_size
                await asyncio.sleep(3)
            else:
                if progress is not None and task_id is not None:
                    progress.update(task_id, status=STATUS.FAILED.value)
                if progress_callback:
                    progress_callback(status="failed")
                raise e

    else:
        return
    if progress is not None and task_id is not None:
        progress.update(task_id, status=STATUS.COMPLETED.value)
    if progress_callback:
        progress_callback(status="completed")
    if callback:
        _run_callback(callback)


async def download_file_multipart(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    progress: Optional[Progress],
    url: Union[str, Callable[[], str], Callable[[], Awaitable[str]]],
    dest_path: str,
    filename: str,
    retry_times: int = 3,
    chunk_size_mb: int = 10,
    cookies: Optional[dict] = None,
    headers: Optional[dict] = None,
    callback: Optional[Callable] = None,
    quota_deduct_callback: Optional[Callable[[bool], None]] = None,
    progress_callback: Optional[Callable[..., None]] = None,
    *,
    report: Optional[ProgressReporter] = None,
):
    """
    下载文件

    :param session: aiohttp.ClientSession 对象
    :param semaphore: 控制并发的信号量
    :param progress: 进度条对象
    :param url: 下载链接或者其 Supplier
    :param dest_path: 目标路径
    :param filename: 文件名
    :param retry_times: 重试次数
    :param headers: 请求头
    :param cookies: 请求的 cookies
    :param callback: 下载完成后的回调函数
    :param quota_deduct_callback: 流量配额扣减回调函数,参数为是否实际扣减
    :param progress_callback: 进度回调函数
    """
    if headers is None:
        headers = {}

    file_path = os.path.join(dest_path, filename)
    filename_downloading = f"{file_path}.mp.downloading"

    if not await aio_os.path.exists(dest_path):
        await aio_os.makedirs(dest_path, exist_ok=True)

    if await aio_os.path.exists(file_path):
        quota_deduct_callback(False) if quota_deduct_callback else None
        if progress is not None:
            info(f"[blue]{filename} 已经存在[/blue]")
        if progress_callback:
            progress_callback(status="skipped")
        return

    if progress is not None:
        log("开始下载文件:", filename)
    if report is not None:
        report(Phase.WAITING.value, 0, None)
    if progress_callback:
        progress_callback(status="downloading")

    part_paths = []
    part_expected_sizes = []
    task_id = None

    state_manager: Optional[StateManager] = None
    published = False
    try:
        async with _get_head_request_semaphore():
            # 获取文件信息，请求以获取文件大小
            # 控制并发，避免过多并发请求触发服务器限流
            url = await fetch_url(url)  # 对 url 重新赋值，以对其结果进行缓存
            total_size = await _fetch_content_length(
                session,
                url,
                headers=headers,
                cookies=cookies,
                quota_deduct_callback=quota_deduct_callback,
            )

        chunk_size = determine_chunk_size(file_size=total_size, base_chunk_mb=chunk_size_mb)
        num_chunks = math.ceil(total_size / chunk_size)

        tasks = []

        meter = PartProgress(report, total_size)
        for i in range(num_chunks):
            part_path = os.path.join(dest_path, f"{filename}.mp.{i + 1:03d}.downloading")
            part_paths.append(part_path)
            if await aio_os.path.exists(part_path):
                start = i * chunk_size
                meter.align(start, (await aio_os.stat(part_path)).st_size, min(chunk_size, total_size - start))

        meter.phase(Phase.DOWNLOADING)
        if progress is not None:
            task_id = progress.add_task("download", filename=filename, status=STATUS.WAITING.value, total=total_size, completed=meter.completed)
            state_manager = StateManager(progress=progress, task_id=task_id, progress_callback=progress_callback)

        for i, start in enumerate(range(0, total_size, chunk_size)):
            end = min(start + chunk_size - 1, total_size - 1)
            part_expected_sizes.append(end - start + 1)

            task = _download_part(
                session=session,
                semaphore=semaphore,
                url=url,
                start=start,
                end=end,
                part_path=part_paths[i],
                state_manager=state_manager,
                meter=meter,
                cookies=cookies,
                headers=headers,
                retry_times=retry_times,
            )
            tasks.append(task)

        workers = [asyncio.create_task(task) for task in tasks]
        try:
            await asyncio.gather(*workers)
        except (RangeNotSupportedError, asyncio.CancelledError):
            # gather 可能在首个工作者取消时就返回；回退或向上传递取消前等待所有文件关闭。
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            raise

        assert len(part_paths) == len(part_expected_sizes)
        results = await asyncio.gather(*[asyncio.to_thread(_sync_validate_part, part_paths[i], part_expected_sizes[i]) for i in range(num_chunks)])
        if all(results):
            meter.phase(Phase.MERGING)
            if state_manager is not None:
                await state_manager.request_status_update(part_id=StateManager.PARENT_ID, status=STATUS.MERGING)
            await asyncio.to_thread(_sync_merge_parts, part_paths, filename_downloading)
            meter.phase(Phase.PUBLISHING)
            await aio_os.rename(filename_downloading, file_path)
            published = True
        elif state_manager is not None:
            # 如果有任何一个分片校验失败，则视为下载失败
            await state_manager.request_status_update(part_id=StateManager.PARENT_ID, status=STATUS.FAILED)

    except RangeNotSupportedError:
        # 尝试清理临时文件
        state_manager = None
        if report is not None:
            report(Phase.FALLBACK.value, 0, None)
        cleanup_tasks = []
        for part_path in part_paths:
            if await aio_os.path.exists(part_path):
                cleanup_tasks.append(aio_os.remove(part_path))
        if await aio_os.path.exists(filename_downloading):
            cleanup_tasks.append(aio_os.remove(filename_downloading))

        if cleanup_tasks:
            await asyncio.gather(*cleanup_tasks)

        debug("服务器不支持分片下载，使用普通下载方式")
        await download_file(
            session=session,
            semaphore=semaphore,
            progress=progress,
            url=url,
            dest_path=dest_path,
            filename=filename,
            retry_times=retry_times,
            headers=headers,
            callback=callback,  # 回退后仅由实际发布文件的单流执行回调
            task_id=task_id,
            resumable=False,
            progress_callback=progress_callback,
            report=report,
        )

    finally:
        if published:
            if task_id is not None and state_manager is not None:
                await state_manager.request_status_update(part_id=StateManager.PARENT_ID, status=STATUS.COMPLETED)
            if progress_callback:
                progress_callback(status="completed")

            cleanup_tasks = [aio_os.remove(p) for p in part_paths if await aio_os.path.exists(p)]
            if cleanup_tasks:
                results = await asyncio.gather(*cleanup_tasks, return_exceptions=True)
                for result in results:
                    if isinstance(result, Exception):
                        info(f"[yellow]下载已完成，但清理分片失败：{result}[/yellow]")
            if callback:
                _run_callback(callback)
        else:
            if task_id is not None and state_manager is not None:
                await state_manager.request_status_update(part_id=StateManager.PARENT_ID, status=STATUS.FAILED)
                if progress_callback:
                    # 故障转移时，state_manager 会被置为 None，避免了重复调用
                    progress_callback(status="failed")


@async_retry()
async def _fetch_content_length(
    session: aiohttp.ClientSession,
    url: str,
    cookies: Optional[dict] = None,
    headers: Optional[dict] = None,
    quota_deduct_callback: Optional[Callable[[bool], None]] = None,
) -> int:
    """
    获取文件的内容长度（字节数）

    :note: 这个请求完成后，服务器就会记录这次下载，并消耗对应的流量配额，详细的规则请参考网站说明：
    - 注 1 : 訂閱連載中的漫畫，有更新時自動推送的卷(冊)，暫不計算在使用額度中，不扣減使用額度。
    - 注 2 : 對同一卷(冊)書在 12 小時內重複*下載*，不會重複扣減額度。但重復推送是會扣減的。

    :param session: aiohttp.ClientSession 对象
    :param url: 文件 URL
    :param headers: 请求头
    :param cookies: 请求的 cookies
    :return: 文件大小（字节数）
    """
    if headers is None:
        headers = {}

    probe_headers = _file_headers(headers)
    probe_headers["Range"] = "bytes=0-0"

    async with session.get(url, cookies=cookies, headers=probe_headers, allow_redirects=True, auto_decompress=False) as response:
        # 普通下载链接可能不支持 HEAD 请求，尝试使用 GET 请求获取文件大小
        # see: https://github.com/chrisis58/kmoe-manga-downloader/issues/25
        response.raise_for_status()
        quota_deduct_callback(True) if quota_deduct_callback else None
        if _content_encoding(response) != "identity":
            raise RangeNotSupportedError("编码响应不支持按文件偏移探测。")

        debug("请求响应状态码:", response.status)
        debug("请求头:", sanitize_headers(response.request_info.headers))
        debug("响应头:", sanitize_headers(response.headers))

        if "Content-Range" not in response.headers:
            raise RangeNotSupportedError("响应头中缺少 Content-Range。")

        cr = response.headers["Content-Range"]
        start, end, total_size = resolve_content_range(cr)

        # fmt: off
        debug("解析 Content-Range:", cr, "得到 start:", start, "end:", end, "total_size:", total_size)
        # fmt: on

        if total_size is None:
            raise RangeNotSupportedError("服务器未提供完整的文件大小信息。", content_range=cr)

        if start != 0 or end != 0:
            raise RangeNotSupportedError("服务器不支持范围请求，无法进行分片下载。", content_range=cr)

        return total_size


async def _download_part(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    url: str,
    start: int,
    end: int,
    part_path: str,
    state_manager: Optional[StateManager],
    cookies: Optional[dict] = None,
    headers: Optional[dict] = None,
    retry_times: int = 3,
    meter: Optional[PartProgress] = None,
):
    if headers is None:
        headers = {}

    local_headers = _file_headers(headers)
    capacity = end - start + 1

    def advance(size: int) -> None:
        nonlocal resume_from
        resume_from += size
        if meter is not None:
            meter.align(start, resume_from, capacity)
            meter.phase(Phase.DOWNLOADING)
        if state_manager is not None:
            state_manager.advance(size)

    block_size = 8192
    attempts_left = retry_times + 1

    while attempts_left > 0:
        attempts_left -= 1

        try:
            resume_from = (await aio_os.path.getsize(part_path)) if await aio_os.path.exists(part_path) else 0
            if meter is not None:
                meter.align(start, resume_from, capacity)

            if resume_from >= (end - start + 1):
                return

            current_start = start + resume_from
            local_headers["Range"] = f"bytes={current_start}-{end}"

            async with semaphore:
                debug("开始下载分片:", os.path.basename(part_path), "范围:", current_start, "-", end)
                async with session.get(url, cookies=cookies, headers=local_headers, auto_decompress=False) as response:
                    response.raise_for_status()
                    if _content_encoding(response) != "identity":
                        raise RangeNotSupportedError("编码响应不支持按文件偏移写入分片。")
                    if state_manager is not None:
                        await state_manager.request_status_update(part_id=start, status=STATUS.DOWNLOADING)
                    await write_response(response.content, part_path, resume_from, block_size, advance)
                if state_manager is not None:
                    await state_manager.pop_part(part_id=start)
                    log("分片", os.path.basename(part_path), "下载完成。")
            return

        except (RangeNotSupportedError, QuotaExceededError):
            raise

        except asyncio.CancelledError:
            # 如果任务被取消，更新状态为已取消
            if state_manager is not None:
                await state_manager.request_status_update(part_id=start, status=STATUS.CANCELLED)
            raise

        except Exception as e:
            if attempts_left > 0:
                if meter is not None:
                    meter.phase(Phase.RETRYING)
                if state_manager is not None:
                    await state_manager.request_status_update(part_id=start, status=STATUS.WAITING)
                await asyncio.sleep(3)
            elif state_manager is not None:
                # console.print(f"[red]分片 {os.path.basename(part_path)} 下载失败: {e}[/red]")
                debug("分片", os.path.basename(part_path), "下载失败:", e)
                await state_manager.request_status_update(part_id=start, status=STATUS.PARTIALLY_FAILED)


def _sync_validate_part(part_path: str, expected_size: int) -> bool:
    """
    使用同步的 IO 来验证分片文件的完整性。

    :param part_path: 分片文件路径
    :param expected_size: 预期的文件大小
    :return: 如果文件大小匹配则返回 True，否则返回 False
    :note: 这个函数应该在线程池中运行。
    :usage: await asyncio.to_thread(_sync_validate_part, part_path, expected_size)
    """
    if not os.path.exists(part_path):
        return False
    actual_size = os.path.getsize(part_path)
    return actual_size == expected_size


def _sync_merge_parts(part_paths: list[str], final_path: str):
    """
    使用同步的 IO 来合并文件。

    :param part_paths: 分片文件路径列表
    :param final_path: 最终合并后的文件路径
    :note: 这个函数应该在线程池中运行。
    :usage: await asyncio.to_thread(_sync_merge_parts, part_paths, final_path)
    """
    debug("合并分片到最终文件:", final_path)
    try:
        with open(final_path, "wb") as final_file:
            for part_path in part_paths:
                with open(part_path, "rb") as part_file:
                    shutil.copyfileobj(part_file, final_file)
    except Exception as e:
        if os.path.exists(final_path):
            os.remove(final_path)
        raise e


def determine_chunk_size(
    file_size: int,
    base_chunk_mb: int = 10,
    max_chunks_limit: int = 100,
    min_chunk_threshold_factor: float = 0.2,
) -> int:
    """
    计算合适的分片大小以优化下载性能。

    TODO: 这个算法可以进一步优化，例如考虑网络状况、服务器限制等因素。10 这个魔法数字也许可以调整。
    需要收集更多的信息：
    - 文件大小的分布
    - 用户的下载速度分布
    - 连接开销的大致值

    :param file_size: 文件总大小（字节）
    :param base_chunk_mb: 基础分片大小 (MB)
    :param max_chunks_limit: 限制的最大分片数
    :param min_chunk_threshold_factor: 最小分片的体积因子
    :return: 最佳的每个分片的大小（字节）
    """
    base_chunk = int(base_chunk_mb * 1024 * 1024)

    if not isinstance(file_size, int) or file_size <= 0:
        # 如果文件大小不正常，返回基础分片大小
        return base_chunk

    if file_size <= base_chunk * (1 + min_chunk_threshold_factor):
        # 如果文件较小，直接使用单分片下载，避免无谓的分片开销
        # 例如 10.2MB 会被视为单分片下载
        return file_size

    num_chunks = math.ceil(file_size / base_chunk)

    if num_chunks > max_chunks_limit:
        # 如果文件太大导致分片数量过多 (2GB -> 200 块)
        # 增加分片大小，将分片数限制在 100
        return int(math.ceil(file_size / max_chunks_limit))

    # 计算最后一个分片的大小，如果过小则调整分片大小
    # 例如 250.2MB - (10MB * (26 - 1)) = 0.2MB
    last_chunk_size = file_size - (base_chunk * (num_chunks - 1))

    if last_chunk_size < base_chunk * min_chunk_threshold_factor:
        # 如果最后一个分片过小，则均摊到前面的分片中
        # 例如 250.2 / 25 = 10.008MB
        return int(math.ceil(file_size / (num_chunks - 1)))
    else:
        return base_chunk


CHAR_MAPPING = {
    "\\": "＼",
    "/": "／",
    ":": "：",
    "*": "＊",
    "?": "？",
    '"': "＂",
    "<": "＜",
    ">": "＞",
    "|": "｜",
}
DEFAULT_ILLEGAL_CHARS_REPLACEMENT = "_"
ILLEGAL_CHARS_RE = re.compile(r'[\\/:*?"<>|]')


def readable_safe_filename(name: str) -> str:
    """
    将字符串转换为安全的文件名，替换掉非法字符。
    """

    def replace_char(match):
        char = match.group(0)
        return CHAR_MAPPING.get(char, DEFAULT_ILLEGAL_CHARS_REPLACEMENT)

    return ILLEGAL_CHARS_RE.sub(replace_char, name).strip()


@deprecated("请使用 'readable_safe_filename'")
def safe_filename(name: str) -> str:
    """
    替换非法文件名字符为下划线
    """
    return re.sub(r'[\\/:*?"<>|]', "_", name)


def format_filename(book_name: str, volume_name: str, file_format: str) -> str:
    return readable_safe_filename(f"[Kmoe][{book_name}][{volume_name}].{file_format}")


async def fetch_url(
    url: Union[str, Callable[[], str], Callable[[], Awaitable[str]]],
) -> str:
    """
    获取下载链接的包装函数，支持直接传入字符串或异步/同步的 Supplier 函数。

    :note: 不包含重试机制，调用方需自行处理。
    :param url: 下载链接或其 Supplier
    :return: 下载链接
    """

    if callable(url):
        result = url()
        if asyncio.iscoroutine(result) or isinstance(result, Awaitable):
            # 如果 url() 是一个异步函数，等待它
            return await result
        # 如果 url() 是一个同步函数，直接返回
        return result
    elif isinstance(url, str):
        # 如果 url 只是个字符串，直接返回
        return url


def resolve_content_range(
    content_range_header: Optional[str],
) -> tuple[int, int, Optional[int]]:
    """
    解析 Content-Range 头以获取文件的起始字节、结束字节和总大小。

    :param content_range_header: Content-Range 头
    :return: (start, end, total)
    :raises RangeNotSupportedError: 如果无法解析 Content-Range 头
    """
    if not content_range_header:
        raise RangeNotSupportedError("缺少 Content-Range 头", content_range="N/A")

    match = CONTENT_RANGE_PATTERN.search(content_range_header)
    if not match:
        raise RangeNotSupportedError("无法解析 Content-Range 头", content_range=content_range_header)

    start_str, end_str, total_size_str = match.group(1), match.group(2), match.group(3)

    total_size = int(total_size_str) if total_size_str != "*" else None

    return int(start_str), int(end_str), total_size
