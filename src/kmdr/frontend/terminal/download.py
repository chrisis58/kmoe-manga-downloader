"""从公开下载结果展示终端进度，或根据检查结果请求确认。"""

import asyncio
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Optional

from rich.cells import cell_len
from rich.console import Console
from rich.live import Live
from rich.progress import BarColumn, DownloadColumn, Progress, ProgressColumn, Task, TaskID, TimeRemainingColumn, TransferSpeedColumn
from rich.prompt import Confirm
from rich.table import Column
from rich.text import Text

from kmdr.engine import BatchResult, BatchSnapshot, BatchState, BatchSummary, Downloader, ErrorInfo, QuotaCheck, VolumeState, VolumeTaskSnapshot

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
    console.log(Text(warning, style="red"))
    return True


def _literal(text: str) -> str:
    """站点元数据以单行纯文本展示，不解释 Rich 标记或控制字符。"""
    return "".join(char if char.isprintable() else " " for char in text)


def summary_text(state: BatchState, counts: BatchSummary, failure: Optional[ErrorInfo] = None) -> str:
    summary = (
        f"批次{_BATCH_STATES[state]}：选中 {counts.selected}，完成 {counts.completed}，"
        f"跳过 {counts.skipped}，失败 {counts.failed}，取消 {counts.cancelled}"
    )
    if failure:
        summary += f"；首因 [{failure.code}] {_literal(failure.reason)}"
    return summary


def _summary(snapshot: BatchSnapshot) -> str:
    return summary_text(snapshot.state, snapshot.summary, snapshot.result.first_failure if snapshot.result else None)


def _status(task: VolumeTaskSnapshot) -> str:
    label = _VOLUME_STATES[task.state]
    if task.phase and task.state is VolumeState.RUNNING:
        label += f"（{_literal(task.phase)}）"
    return label


def _has_recent_transfer(task: Task) -> bool:
    changed_at = task.fields["changed_at"]
    return task.fields["running"] and changed_at is not None and task.get_time() - changed_at < _IDLE_SECONDS


class _Filename(ProgressColumn):
    def __init__(self, width: int):
        self.limit = width
        super().__init__(table_column=Column(no_wrap=True, max_width=width, overflow="ellipsis"))

    def render(self, task: Task) -> Text:
        # 书名过长时优先保留能区分各行的卷名。文件名中的方括号不是 Rich 标记。
        filename = task.fields["filename"]
        label = filename if filename and cell_len(filename) <= self.limit else task.description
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
        return super().render(task) if _has_recent_transfer(task) else Text("?", style="progress.data.speed")


class _FreshEta(TimeRemainingColumn):
    # 停滞和恢复要按当前时钟判断，不能复用前一次绘制缓存。
    max_refresh = None

    def render(self, task: Task) -> Text:
        return super().render(task) if _has_recent_transfer(task) else Text("-:--:--", style="progress.remaining")


class _VolumeProgress(Progress):
    summary = ""
    _width = 0

    @staticmethod
    def _columns(width: int):
        # 1.4 的列顺序。给计数、状态和进度条留出空间，窗口变窄时先收起估算。
        reserved = 69 if width >= 80 else 42 if width >= 52 else 26
        yield _Filename(max(6, width - reserved))
        yield _Status(table_column=Column(justify="right", no_wrap=True))
        if width >= 52:
            yield _Percentage(table_column=Column(justify="right", no_wrap=True))
            yield BarColumn(bar_width=None, table_column=Column(ratio=1))
        yield DownloadColumn()
        if width >= 80:
            yield "["
            yield _FreshSpeed()
            yield ","
            yield _FreshEta()
            yield "]"

    def get_renderables(self):
        # Rich 初始化时也会请求空帧，此时尚未绑定控制台。全跳过时也只需要汇总。
        tasks = self.tasks
        summary = Text(self.summary)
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
        if self.summary:
            yield summary


@dataclass(frozen=True)
class _Row:
    id: TaskID
    display_order: int
    total: Optional[int]
    completed: int
    changed_at: Optional[float]


class ProgressRenderer:
    """一次观察对应一个 Live；内部 Progress 仅作为展示对象。"""

    def __init__(self, console: Console, *, get_time=None):
        self._progress = _VolumeProgress(console=console, auto_refresh=False, get_time=get_time, expand=True)
        self._live = Live(self._progress, console=console, auto_refresh=False, redirect_stdout=False, redirect_stderr=False)
        self._rows: dict[str, _Row] = {}

    def __enter__(self):
        self._live.__enter__()
        return self

    def __exit__(self, *exc):
        self._live.__exit__(*exc)

    def update(self, snapshot: BatchSnapshot) -> None:
        """以公开任务标识更新行，同名卷不会混用进度。"""
        now = self._progress.get_time()
        for task in snapshot.tasks:
            description = _literal(task.volume.name)
            previous = self._rows.get(task.task_id)
            display_order = previous.display_order if previous is not None else len(self._rows)
            if previous is not None and previous.total is not None and task.total_bytes is None:
                # Rich 的 update(total=None) 表示不改总量，不能用它恢复为未知。
                self._progress.remove_task(previous.id)
                previous = None
            changed_at = previous.changed_at if previous else None
            if previous and task.completed_bytes > previous.completed:
                if changed_at is not None and now - changed_at >= _IDLE_SECONDS:
                    # 恢复时只采集新的真实增量，不把停滞前的样本带入新一段估计。
                    self._progress.reset(previous.id, total=task.total_bytes, completed=previous.completed)
                changed_at = now
            elif previous and task.completed_bytes < previous.completed:
                # 重试或回退扣除的字节不属于新的速度样本，同时丢弃前一尝试的估计。
                changed_at = None
                self._progress.reset(previous.id, total=task.total_bytes, completed=task.completed_bytes)
            status = _LIVE_STATES[task.state]
            if task.state is VolumeState.RUNNING:
                status = _LIVE_PHASES.get(task.phase, status)
            fields = {
                "display_order": display_order,
                "changed_at": changed_at,
                "running": task.state is VolumeState.RUNNING,
                "filename": _literal(task.filename) if task.filename else None,
                "status": status,
                "priority": (task.state is not VolumeState.FAILED, task.state is not VolumeState.RUNNING, display_order),
            }
            if previous is None:
                row = self._progress.add_task(description, total=task.total_bytes, completed=task.completed_bytes, **fields)
            else:
                row = previous.id
                self._progress.update(row, description=description, total=task.total_bytes, completed=task.completed_bytes, refresh=False, **fields)
            self._rows[task.task_id] = _Row(row, display_order, task.total_bytes, task.completed_bytes, changed_at)
        self._progress.summary = _summary(snapshot)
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


async def _render_live(downloader: Downloader, batch_id: str, console: Console) -> Optional[BatchResult]:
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

    with ProgressRenderer(console, get_time=clock.time) as renderer:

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


async def render_batch(downloader: Downloader, batch_id: str, console: Console, *, interactive: bool = True) -> Optional[BatchResult]:
    """返回已展示的终态；提前停止展示不查询、等待或取消批次。"""
    if _interactive(console, interactive):
        return await _render_live(downloader, batch_id, console)
    else:
        shown = None
        previous_summary = ""
        previous_rows: dict[str, str] = {}
        async with _watch(downloader, batch_id) as snapshots:
            async for snapshot in snapshots:
                summary = _summary(snapshot)
                lines = [summary] if summary != previous_summary else []
                previous_summary = summary
                for task in snapshot.tasks:
                    total = "未知" if task.total_bytes is None else str(task.total_bytes)
                    line = f"{_literal(task.volume.name)} · {_status(task)}：{task.completed_bytes}/{total} 字节"
                    if line != previous_rows.get(task.task_id):
                        lines.append(line)
                        previous_rows[task.task_id] = line
                if lines:
                    console.log(Text("\n".join(lines)))
                shown = snapshot.result
        return shown
