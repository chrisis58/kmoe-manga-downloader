"""从公开下载结果展示终端进度，或根据检查结果请求确认。"""

import asyncio
import sys
from collections import defaultdict
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Optional

from rich.cells import cell_len
from rich.console import Console
from rich.filesize import decimal
from rich.live import Live
from rich.progress import BarColumn, DownloadColumn, Progress, ProgressColumn, Task, TaskID, TimeRemainingColumn, TransferSpeedColumn
from rich.prompt import Confirm
from rich.table import Column
from rich.text import Text

from kmdr.engine import (
    BatchResult,
    BatchSnapshot,
    BatchState,
    BatchSummary,
    Downloader,
    ErrorInfo,
    Notice,
    QuotaCheck,
    VolumeState,
    VolumeTaskSnapshot,
)

_BATCH_STATES = {
    BatchState.QUEUED: "等待中",
    BatchState.RUNNING: "下载中",
    BatchState.STOPPING: "收尾中",
    BatchState.SUCCEEDED: "已完成",
    BatchState.FAILED: "失败",
    BatchState.CANCELLED: "已取消",
}
_VOLUME_STATES = {
    VolumeState.QUEUED: "等待中",
    VolumeState.RUNNING: "处理中",
    VolumeState.COMPLETED: "已完成",
    VolumeState.SKIPPED: "已跳过",
    VolumeState.FAILED: "失败",
    VolumeState.CANCELLED: "已取消",
}
_TERMINAL_STATES = {BatchState.SUCCEEDED, BatchState.FAILED, BatchState.CANCELLED}
_LIVE_STATES = {
    VolumeState.QUEUED: ("等待中", "blue"),
    VolumeState.RUNNING: ("处理中", "cyan"),
    VolumeState.COMPLETED: ("完成", "green"),
    VolumeState.SKIPPED: ("已跳过", "yellow"),
    VolumeState.FAILED: ("失败", "red"),
    VolumeState.CANCELLED: ("已取消", "yellow"),
}
_LIVE_PHASES = {
    "waiting": ("等待中", "blue"),
    "downloading": ("下载中", "cyan"),
    "retrying": ("重试中", "yellow"),
    "merging": ("合并中", "magenta"),
    "fallback": ("回退中", "yellow"),
    "publishing": ("保存中", "magenta"),
}
_IDLE_SECONDS = 1.0


def _interactive(console: Console, enabled: bool) -> bool:
    return enabled and console.is_interactive and console.is_terminal and not console.is_dumb_terminal


def _stdin_is_interactive() -> bool:
    stream = sys.stdin
    try:
        if stream is None or getattr(stream, "closed", False):
            return False
        isatty = getattr(stream, "isatty", None)
        return callable(isatty) and bool(isatty())
    except (OSError, ValueError):
        # 只处理输入能力探测错误；实际提示和读取的异常照常传播。
        return False


def log_lines(console: Console, message: str) -> None:
    # Rich 的 log 表格会按终端宽度截断长文件名和错误提示，管道中应保持一条记录一行。
    prefix = console.get_datetime().strftime("[%Y-%m-%d %H:%M:%S] ")
    console.print(Text(prefix + message.replace("\n", "\n" + prefix)), soft_wrap=True)


def confirm_download(check: QuotaCheck, console: Console, *, interactive: bool = True) -> bool:
    """只使用引擎的预检结论，余额不足时默认拒绝；无法交互则警告并继续。"""
    if not check.insufficient:
        return True
    warning = f"警告：当前下载所需额度约为 {check.required_mb:.2f} MB，当前剩余额度 {check.available_mb:.2f} MB，可能无法正常完成下载。"
    if _interactive(console, interactive) and _stdin_is_interactive():
        if Confirm.ask(f"[red]{warning}是否继续下载？[/red]", default=False, console=console):
            return True
        console.print("用户取消下载。")
        return False
    log_lines(console, warning)
    return True


def _literal(text: str) -> str:
    """站点元数据以单行纯文本展示，不解释 Rich 标记或控制字符。"""
    return "".join(char if char.isprintable() else " " for char in text)


def summary_text(state: BatchState, counts: BatchSummary, failure: Optional[ErrorInfo] = None) -> Text:
    # 全跳过和空选不强调成功；零值不使用警示色，避免把“失败 0”误读为出错。
    title_style = {
        BatchState.SUCCEEDED: "bold green" if counts.completed else "bold",
        BatchState.FAILED: "bold red",
        BatchState.CANCELLED: "bold magenta",
    }.get(state, "")
    summary = Text()
    summary.append(f"批次{_BATCH_STATES[state]}", style=title_style)
    fields = (
        ("选中", counts.selected, "cyan"),
        ("完成", counts.completed, "bold green"),
        ("跳过", counts.skipped, "bold yellow"),
        ("失败", counts.failed, "bold red"),
        ("取消", counts.cancelled, "bold magenta"),
    )
    for index, (label, count, color) in enumerate(fields):
        summary.append("，" if index else "：")
        summary.append(f"{label} {count}", style=color if count else "dim")
    if failure:
        summary.append("；")
        summary.append(f"首因 [{failure.code}] {_literal(failure.reason)}", style="red")
    return summary


def _summary(snapshot: BatchSnapshot) -> Text:
    return summary_text(snapshot.state, snapshot.summary, snapshot.result.first_failure if snapshot.result else None)


def _new_warnings(snapshot: BatchSnapshot, shown: set[tuple[str, Notice]]) -> dict[tuple[str, Notice], str]:
    # 合并快照可能直接到达终态，也可能先看到在途提示。输出成功后才登记，便于等待路径兜底。
    pending = {}
    for task in snapshot.tasks:
        notices = task.notices + (task.result.warnings if task.result else ())
        for notice in notices:
            key = (task.task_id, notice)
            if key not in shown and key not in pending:
                pending[key] = f"{_literal(task.volume.name)}：{notice.value}"
    return pending


def _has_recent_transfer(task: Task) -> bool:
    changed_at = task.fields["changed_at"]
    return task.fields["running"] and changed_at is not None and task.get_time() - changed_at < _IDLE_SECONDS


class _Filename(ProgressColumn):
    def __init__(self, width: int):
        self.limit = width
        super().__init__(table_column=Column(no_wrap=True, max_width=width, overflow="ellipsis"))

    def render(self, task: Task) -> Text:
        # 优先省略各行相同的书名，保留用于区分任务的卷名和扩展名。
        filename = task.fields["filename"] or ""
        label = filename or task.description
        if cell_len(label) > self.limit:
            label = task.description
            prefix, sep, suffix = filename.rpartition(f"[{label}]")
            if sep and cell_len(sep + suffix) < self.limit:
                head = Text(prefix)
                head.truncate(self.limit - cell_len(sep + suffix), overflow="ellipsis")
                label = head.plain + sep + suffix
        return Text(label, style="blue", no_wrap=True, overflow="ellipsis")


class _Status(ProgressColumn):
    def render(self, task: Task) -> Text:
        label, color = task.fields["status"]
        return Text(label, style=color, justify="right")


class _Percentage(ProgressColumn):
    def render(self, task: Task) -> Text:
        return Text(f"{task.percentage:.1f}%" if task.total else "--.-%", justify="right")


class _FreshSpeed(TransferSpeedColumn):
    def render(self, task: Task) -> Text:
        if task.fields["keep_speed"] or _has_recent_transfer(task):
            return super().render(task)
        return Text("?", style="progress.data.speed")


class _FreshEta(TimeRemainingColumn):
    # 停滞和恢复要按当前时钟判断，不能复用前一次绘制缓存。
    max_refresh = None

    def render(self, task: Task) -> Text:
        if task.fields["succeeded"]:
            return Text("0:00:00", style="progress.remaining")
        return super().render(task) if _has_recent_transfer(task) else Text("-:--:--", style="progress.remaining")


class _VolumeProgress(Progress):
    summary: Optional[Text] = None
    _width = 0

    @staticmethod
    def _columns(width: int):
        # 1.4 的列顺序。给计数、状态和进度条留出空间，窗口变窄时先收起估算。
        reserved = 60 if width >= 80 else 34 if width >= 52 else 23
        if width < 34:
            reserved = 14 if width >= 20 else 7
        yield _Filename(max(4, width - reserved))
        yield _Status(table_column=Column(justify="right", no_wrap=True))
        if width >= 52 or 20 <= width < 34:
            yield _Percentage(table_column=Column(justify="right", no_wrap=True))
        if width >= 52:
            yield BarColumn(bar_width=None, table_column=Column(ratio=1))
        if width >= 34:
            yield DownloadColumn()
        if width >= 80:
            yield "["
            yield _FreshSpeed()
            yield ","
            yield _FreshEta()
            yield "]"

    def get_renderables(self):
        # Rich 初始化时也会请求空帧，此时尚未绑定控制台。全跳过时也只需要汇总。
        if self.summary is None:
            return
        tasks = self.tasks
        summary = Text(self.summary.plain) if self.console.no_color else self.summary
        if tasks:
            width, height = self.console.size
            if width != self._width:
                self.columns = tuple(self._columns(width))
                self._width = width
            # Live 默认裁掉末尾行。短窗口先为汇总留行，再优先保留失败和在途任务。
            available = max(0, height - len(summary.wrap(self.console, width)))
            if len(tasks) > available:
                tasks = sorted(tasks, key=lambda task: task.fields["priority"])[:available]
            # Rich 行在总量退回未知时会重建；首见顺序与 Rich 行 ID 无关。
            if tasks:
                yield self.make_tasks_table(sorted(tasks, key=lambda task: task.fields["display_order"]))
        yield summary


@dataclass(frozen=True)
class _Row:
    id: TaskID
    display_order: int
    total: Optional[int]
    completed: int
    changed_at: Optional[float]
    finished: bool
    fell_back: bool


class ProgressRenderer:
    """一次观察对应一个 Live；内部 Progress 仅作为展示对象。"""

    def __init__(self, console: Console, *, get_time=None, verbose: bool = False, shown_warnings: Optional[set[tuple[str, Notice]]] = None):
        self._progress = _VolumeProgress(console=console, auto_refresh=False, get_time=get_time, expand=True)
        self._live = Live(self._progress, console=console, auto_refresh=False, redirect_stdout=False, redirect_stderr=False)
        self._rows: dict[str, _Row] = {}
        self._details = defaultdict(_LogRow) if verbose else None
        self._shown_warnings = shown_warnings if shown_warnings is not None else set()

    def __enter__(self):
        self._live.__enter__()
        return self

    def __exit__(self, *exc):
        self._live.__exit__(*exc)

    def update(self, snapshot: BatchSnapshot) -> None:
        """以公开任务标识更新行，同名卷不会混用进度。"""
        now = self._progress.get_time()
        details = []
        for task in snapshot.tasks:
            previous = self._rows.get(task.task_id)
            if previous and previous.finished:
                # 其他卷继续更新时，不再让 Rich 剔除已完成卷的最终速度样本。
                continue
            if self._details is not None:
                details.extend(self._details[task.task_id].feedback(task))
            description = _literal(task.volume.name)
            display_order = previous.display_order if previous is not None else len(self._rows)
            if previous is not None and previous.total is not None and task.total_bytes is None:
                # Rich 的 update(total=None) 表示不改总量，不能用它恢复为未知。
                self._progress.remove_task(previous.id)
                previous = None
            changed_at = previous.changed_at if previous else None
            if previous and (task.completed_bytes < previous.completed or (task.fell_back and not previous.fell_back)):
                # 合并快照可能跨过回退清零，不能把两次尝试的差值当成同一次传输。
                changed_at = None
                self._progress.reset(previous.id, total=task.total_bytes, completed=task.completed_bytes)
            elif previous and task.completed_bytes > previous.completed:
                if changed_at is not None and now - changed_at >= _IDLE_SECONDS:
                    # 恢复时只采集新的真实增量，不把停滞前的样本带入新一段估计。
                    self._progress.reset(previous.id, total=task.total_bytes, completed=previous.completed)
                changed_at = now
            status = _LIVE_STATES[task.state]
            if task.state is VolumeState.RUNNING:
                status = _LIVE_PHASES.get(task.phase, status)
            finished = task.state is VolumeState.COMPLETED
            fields = {
                "display_order": display_order,
                "changed_at": changed_at,
                "running": task.state is VolumeState.RUNNING,
                "succeeded": finished,
                "keep_speed": finished and changed_at is not None and now - changed_at < _IDLE_SECONDS,
                "filename": _literal(task.filename) if task.filename else None,
                "status": status,
                "priority": (task.state is not VolumeState.FAILED, task.state is not VolumeState.RUNNING, display_order),
            }
            if previous is None:
                row = self._progress.add_task(description, total=task.total_bytes, completed=task.completed_bytes, **fields)
            else:
                row = previous.id
                self._progress.update(row, description=description, total=task.total_bytes, completed=task.completed_bytes, refresh=False, **fields)
            self._rows[task.task_id] = _Row(row, display_order, task.total_bytes, task.completed_bytes, changed_at, finished, task.fell_back)
        self._progress.summary = _summary(snapshot)
        pending = _new_warnings(snapshot, self._shown_warnings)
        if details or pending:
            # 通过 Live 的输出钩子在表格上方一次写完，表格随同刷新，不另补一帧。
            messages = Text("\n".join(details), style="dim")
            if pending:
                messages.append(("\n" if details else "") + "\n".join(pending.values()), style="bold yellow not dim")
            self._progress.console.print(messages)
            self._shown_warnings.update(pending)
        else:
            self.refresh()

    def refresh(self) -> None:
        """只重绘本地视图，不更新任何 Rich 字节或速度样本。"""
        self._live.refresh()


@asynccontextmanager
async def _watch(downloader: Downloader, batch_id: str):
    snapshots = downloader.watch(batch_id)
    try:
        yield snapshots
    finally:
        # 公开返回类型是 AsyncIterator；生成器（以及支持关闭的自定义迭代器）可在提前退出时释放。
        close = getattr(snapshots, "aclose", None)
        if close is not None:
            await close()


def _clock():
    return asyncio.get_running_loop()


async def _render_live(
    downloader: Downloader, batch_id: str, console: Console, shown_warnings: set[tuple[str, Notice]], verbose: bool
) -> Optional[BatchResult]:
    loop = asyncio.get_running_loop()
    clock = _clock()
    ready = loop.create_future()
    timer = None

    def reset_idle():
        nonlocal ready, timer
        if timer is not None:
            timer.cancel()
            timer = None
        if ready.done():
            # 下一轮使用不同的信号，使已经到期、尚未绘制的旧计时失效。
            ready = loop.create_future()

    def arm_idle():
        nonlocal timer
        timer = clock.call_later(_IDLE_SECONDS, ready.set_result, None)

    with ProgressRenderer(console, get_time=clock.time, verbose=verbose, shown_warnings=shown_warnings) as renderer:

        async def observe():
            shown = None
            async with _watch(downloader, batch_id) as snapshots:
                try:
                    async for snapshot in snapshots:
                        reset_idle()
                        renderer.update(snapshot)
                        shown = snapshot.result
                        if snapshot.state not in _TERMINAL_STATES:
                            arm_idle()
                finally:
                    reset_idle()
            return shown

        observer = asyncio.create_task(observe())
        try:
            while not observer.done():
                waiting_for = ready
                await asyncio.wait((observer, waiting_for), return_when=asyncio.FIRST_COMPLETED)
                if not observer.done() and waiting_for is ready:
                    # 观察协程收到快照时同步更新并作废旧信号。同轮就绪时不再补刷。
                    reset_idle()
                    renderer.refresh()
                    arm_idle()
            return await observer
        finally:
            reset_idle()
            if not observer.done():
                observer.cancel()
            await asyncio.gather(observer, return_exceptions=True)


def _log_progress(task: VolumeTaskSnapshot) -> str:
    completed, total = task.completed_bytes, task.total_bytes
    if total is None:
        return f"{decimal(completed)}（总量未知）"
    amount = f"{completed}/{total} 字节" if total < 1000 else f"{decimal(completed)} / {decimal(total)}"
    return f"{completed / total:.1%} · {amount}" if total else amount


@dataclass
class _LogRow:
    """一卷只保留上一行及累计反馈的读取位置，不依赖观察到每次阶段变化。"""

    started: bool = False
    progress: str = ""
    parts: int = 0
    retries: int = 0
    fell_back: bool = False

    def feedback(self, task: VolumeTaskSnapshot):
        name = _literal(task.volume.name)
        for number in task.completed_parts[self.parts :]:
            yield f"{name}：分片 {number} 已完成"
        self.parts = len(task.completed_parts)
        if task.retry_count > self.retries:
            self.retries = task.retry_count
            remaining = f"，最近一次重试时剩余 {task.retries_left} 次（含该次）" if task.retries_left is not None else ""
            yield f"{name}：累计重试 {self.retries} 次{remaining}"
        if task.fell_back and not self.fell_back:
            self.fell_back = True
            yield f"{name}：分片下载已回退到单流下载"

    def changes(self, task: VolumeTaskSnapshot):
        name = _literal(task.volume.name)
        has_started = task.state in (VolumeState.RUNNING, VolumeState.COMPLETED, VolumeState.FAILED) or task.completed_bytes > 0
        if not self.started and task.filename and has_started:
            self.started = True
            yield f"开始下载：{_literal(task.filename)}"
        yield from self.feedback(task)
        label = _VOLUME_STATES[task.state]
        if task.state is VolumeState.RUNNING and task.phase in _LIVE_PHASES:
            label = _LIVE_PHASES[task.phase][0]
        line = f"{name} · {label}：{_log_progress(task)}"
        if line != self.progress:
            self.progress = line
            yield line


async def render_batch(
    downloader: Downloader,
    batch_id: str,
    console: Console,
    *,
    interactive: bool = True,
    verbose: bool = False,
    shown_warnings: Optional[set[tuple[str, Notice]]] = None,
) -> Optional[BatchResult]:
    """返回已展示的终态；提前停止展示不查询、等待或取消批次。"""
    if shown_warnings is None:
        shown_warnings = set()
    if _interactive(console, interactive):
        return await _render_live(downloader, batch_id, console, shown_warnings, verbose)
    shown = None
    previous_summary = ""
    rows = defaultdict(_LogRow)
    async with _watch(downloader, batch_id) as snapshots:
        async for snapshot in snapshots:
            summary = _summary(snapshot).plain
            lines = []
            for task in snapshot.tasks:
                lines.extend(rows[task.task_id].changes(task))
            pending = _new_warnings(snapshot, shown_warnings)
            lines.extend(pending.values())
            if summary != previous_summary:
                lines.append(summary)
                previous_summary = summary
            if lines:
                log_lines(console, "\n".join(lines))
                shown_warnings.update(pending)
            shown = snapshot.result
    return shown
