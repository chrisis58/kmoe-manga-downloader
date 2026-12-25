"""使用真实 Rich、内存终端与公开快照验证终端适配。"""

import asyncio
import io
import re
import sys
from dataclasses import replace

import pytest
from rich.cells import cell_len
from rich.console import Console
from rich.live import Live
from rich.progress import Progress

from kmdr.engine import BatchResult, BatchSnapshot, BatchState, BatchSummary, BusinessError, QuotaCheck, VolumeState, VolumeTaskSnapshot
from kmdr.frontend.terminal import download
from kmdr.frontend.terminal.download import confirm_download, render_batch
from kmdr.kmoe.models import VolInfo, VolumeType

BATCH = "fixture-batch"


class MemoryTerminal(io.StringIO):
    def __init__(self):
        super().__init__()
        self.writes = []

    def write(self, text):
        self.writes.append(text)
        return super().write(text)


def terminal(*, tty=True):
    output = MemoryTerminal()
    return Console(file=output, force_terminal=tty, force_interactive=tty, legacy_windows=False, width=140, log_path=False), output


def snapshot(*amounts, state=BatchState.RUNNING):
    tasks = tuple(
        VolumeTaskSnapshot(
            f"fixture-task-{i}",
            BATCH,
            VolInfo(str(i), "未公开到展示的元数据", False, VolumeType.VOLUME, i, "同名卷" if i < 3 else "第三卷", 1, 1),
            VolumeState.COMPLETED if state is BatchState.SUCCEEDED else VolumeState.RUNNING,
            "传输",
            amount,
            999,
        )
        for i, amount in enumerate(amounts, 1)
    )
    return BatchSnapshot(BATCH, state, BatchSummary(selected=len(tasks), completed=len(tasks) if state is BatchState.SUCCEEDED else 0), tasks)


class SnapshotSource:
    """只有公开观察入口；任何查询、等待、重启或取消都不符合测试路径。"""

    def __init__(self, values, after_snapshot=None):
        self.values = values
        self.after_snapshot = after_snapshot
        self.calls = []
        self.closed = False

    async def watch(self, batch_id, *, min_interval=0.25):
        self.calls.append((batch_id, min_interval))
        try:
            for value in self.values:
                yield value
                if self.after_snapshot is not None:
                    self.after_snapshot()
        finally:
            self.closed = True


@pytest.mark.parametrize("first_is_final", [False, True])
def test_rich_renders_each_snapshot_once(monkeypatch, first_is_final):
    console, output = terminal()
    clock = ManualClock()
    monkeypatch.setattr(download, "_clock", lambda: clock)
    frames = []
    started = []
    start = Live.start
    first_write = 0

    def start_live(live, *args, **kwargs):
        nonlocal first_write
        started.append(live)
        progress = live.renderable
        assert isinstance(progress, Progress)
        assert not live.auto_refresh and not progress.live.auto_refresh and not progress.live.is_started
        start(live, *args, **kwargs)
        first_write = len(output.writes)

    def after_snapshot():
        nonlocal first_write
        writes = output.writes[first_write:]
        assert len(writes) == 1  # 统计实际内存终端写入，排除 Live 自身启动、退出。
        frames.append(writes[0])
        first_write = len(output.writes)

    monkeypatch.setattr(Live, "start", start_live)
    final = snapshot(999, 999, 999, state=BatchState.SUCCEEDED)
    values = [final] if first_is_final else [snapshot(10, 20, 30), snapshot(100, 200, 300), final]
    source = SnapshotSource(values, after_snapshot)
    asyncio.run(render_batch(source, BATCH, console))

    assert len(started) == 1 and not started[0].is_started
    assert not started[0].renderable.live.is_started
    assert source.calls == [(BATCH, 0.25)] and source.closed
    assert len(clock.timers) == len(values) - 1 and not clock.deadlines
    assert len(frames) == len(values)
    for frame, value in zip(frames, values):
        assert frame.count("同名卷") == 2 and frame.count("第三卷") == 1
        for task in value.tasks:
            assert str(task.completed_bytes) in frame
    assert "完成 3" in frames[-1]


def test_rich_first_snapshot_all_skipped():
    output = MemoryTerminal()
    console = Console(
        file=output, force_terminal=True, force_interactive=True, legacy_windows=False, color_system="standard", no_color=False, width=100
    )
    counts = BatchSummary(selected=3, skipped=3)
    value = BatchSnapshot(BATCH, BatchState.SUCCEEDED, counts, result=BatchResult(BATCH, BatchState.SUCCEEDED, (), counts))
    asyncio.run(render_batch(SnapshotSource([value]), BATCH, console))
    # 一次快照 + Rich 退出时自身的最后一次渲染。
    assert len([write for write in output.writes if "跳过 3" in write]) == 2
    frame = output.getvalue()
    assert "\x1b[36m选中 3" in frame and "\x1b[1;33m跳过 3" in frame
    assert all(f"\x1b[2m{label} 0" in frame for label in ("完成", "失败", "取消"))
    assert "\x1b[1;31m" not in frame and "\x1b[1;32m" not in frame


def test_terminal_summary_colors_and_plain_log_share_the_same_text():
    from kmdr.frontend.terminal.output import Terminal

    output = MemoryTerminal()
    console = Console(
        file=output, force_terminal=True, force_interactive=True, legacy_windows=False, color_system="standard", no_color=False, width=140
    )
    summary = download.summary_text(BatchState.FAILED, BatchSummary(4, 1, 1, 1, 1), BusinessError(51).info)
    Terminal(console, True).show(summary)
    frame = output.getvalue()
    assert "\x1b[1;31m批次失败" in frame and "\x1b[31m首因 [51]" in frame
    assert "\x1b[1;32m完成 1" in frame and "\x1b[1;31m失败 1" in frame and "\x1b[1;35m取消 1" in frame
    Terminal(console, False).show(summary)
    assert output.writes[-1].endswith(summary.plain + "\n") and "\x1b" not in output.writes[-1]


def test_interactive_progress_matches_14_columns_and_colors():
    output = MemoryTerminal()
    console = Console(
        file=output, force_terminal=True, force_interactive=True, legacy_windows=False, color_system="standard", no_color=False, width=120
    )
    filename = "[Kmoe][示例][red].epub"
    value = snapshot(123)
    phases = [("waiting", 34, "等待中"), ("downloading", 36, "下载中"), ("retrying", 33, "重试中"), ("merging", 35, "合并中")]
    values = [replace(value, tasks=(replace(value.tasks[0], phase=phase, filename=filename),)) for phase, _, _ in phases]
    values.append(snapshot(999, state=BatchState.SUCCEEDED))
    asyncio.run(render_batch(SnapshotSource(values), BATCH, console))
    frames = [write for write in output.writes if "批次" in write]
    for frame, (_, color, label) in zip(frames, phases):
        assert f"\x1b[34m{filename}" in frame and f"\x1b[{color}m{label}" in frame
        row = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", frame).strip().splitlines()[0]
        assert row.index(filename) < row.index(label) < row.index("12.3%") < row.index("123/999 bytes")
        assert re.search(r"\[\s*\?\s*,\s*-:--:--\s*\]", row)
    assert "\x1b[32m完成" in frames[-1] and "100.0%" in frames[-1]


def test_short_terminal_keeps_active_volume_and_batch_totals():
    output = MemoryTerminal()
    console = Console(file=output, force_terminal=True, force_interactive=True, legacy_windows=False, width=80, height=2)
    value = snapshot(999, 999, 30)
    tasks = tuple(replace(row, state=VolumeState.COMPLETED) for row in value.tasks[:2]) + value.tasks[2:]
    active = replace(value, tasks=tasks, summary=BatchSummary(3, completed=2))
    final = snapshot(999, 999, 999, state=BatchState.SUCCEEDED)
    asyncio.run(render_batch(SnapshotSource([active, final]), BATCH, console))
    first = next(write for write in output.writes if "第三卷" in write)
    assert "30/999" in first and "完成 2" in first and "同名卷" not in first
    assert "完成 3" in output.getvalue()


@pytest.mark.parametrize("width", [40, 60, 80, 120])
@pytest.mark.parametrize("failed", [False, True])
def test_live_screen_keeps_state_and_summary_with_wide_labels(width, failed):
    """按终端单元格核对实际 ANSI 输出，长卷名不能把状态和字节数挤掉。"""
    output = MemoryTerminal()
    console = Console(file=output, force_terminal=True, force_interactive=True, legacy_windows=False, width=width, height=12)
    value = snapshot(123, 456)
    rows = tuple(
        replace(row, volume=replace(row.volume, name=f"第{i}卷 [red]中文长卷名" + "番外篇" * 18 + "\n\x1b[2J"), phase="downloading")
        for i, row in enumerate(value.tasks, 1)
    )
    running = replace(value, tasks=rows)
    state = BatchState.FAILED if failed else BatchState.SUCCEEDED
    counts = BatchSummary(2, failed=1, cancelled=1) if failed else BatchSummary(2, completed=2)
    states = (VolumeState.FAILED, VolumeState.CANCELLED) if failed else (VolumeState.COMPLETED,) * 2
    result = BatchResult(BATCH, state, (), counts, BusinessError(51).info if failed else None)
    tasks = tuple(replace(row, state=status, completed_bytes=row.completed_bytes if failed else 999) for row, status in zip(rows, states))
    final = BatchSnapshot(BATCH, state, counts, tasks, result=result)
    assert asyncio.run(render_batch(SnapshotSource([running, final]), BATCH, console)) == result
    rendered = output.getvalue()
    assert rendered.count("\x1b[?25l") == rendered.count("\x1b[?25h") == 1 and "\x1b[2J" not in rendered
    frames = [re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text).strip("\r\n") for text in output.writes if "批次" in text]
    for frame in (frames[0], frames[-1]):
        assert all(cell_len(line) <= width for line in frame.splitlines()), frame
        assert "第1卷" in frame and "第2卷" in frame, frame
    for i, amount in enumerate((123, 456), 1):
        line = next(line for line in frames[0].splitlines() if f"第{i}卷" in line)
        assert "下载中" in line and f"{amount}/999" in line, frames[0]
    for i, label in enumerate(("失败", "已取消") if failed else ("完成", "完成"), 1):
        assert any(f"第{i}卷" in line and label in line for line in frames[-1].splitlines()), frames[-1]
    compact = "".join(frames[-1].split())
    expected = "批次失败：选中2，完成0，跳过0，失败1，取消1；首因[51]站点请求失败" if failed else "批次已完成：选中2，完成2，跳过0，失败0，取消0"
    assert expected in compact, frames[-1]


@pytest.mark.parametrize("tty,interactive", [(False, True), (True, False)])
def test_log_projects_changed_fields_and_public_failure(tty, interactive):
    console, output = terminal(tty=tty)
    first = snapshot(10, 20)
    second = replace(first, tasks=(replace(first.tasks[0], completed_bytes=50), first.tasks[1]))
    original = RuntimeError("Cookie: fixture-cookie; Authorization: fixture-token; https://user:fixture-password@mock.invalid/?ticket=fixture-link")
    failure = BusinessError(51, diagnostic=str(original))
    failure.__cause__ = original
    final = replace(
        second,
        state=BatchState.FAILED,
        summary=BatchSummary(selected=2, failed=1, cancelled=1),
        result=BatchResult(BATCH, BatchState.FAILED, (), BatchSummary(selected=2, failed=1, cancelled=1), first_failure=failure.info),
    )
    source = SnapshotSource([first, second, final])
    asyncio.run(render_batch(source, BATCH, console, interactive=interactive))
    text = output.getvalue()
    assert text.count("10/999") == text.count("20/999") == text.count("50/999") == 1
    assert "失败 1" in text and "取消 1" in text and "[51] 站点请求失败" in text
    for secret in ("fixture-cookie", "fixture-token", "fixture-password", "fixture-link", "未公开到展示的元数据", '"type":'):
        assert secret not in text
    assert source.calls == [(BATCH, 0.25)] and source.closed


@pytest.mark.parametrize("reply,should_continue", [("\n", False), ("n\n", False), ("y\n", True)])
def test_quota_interactive_confirmation(monkeypatch, reply, should_continue):
    console, output = terminal()
    fake_stdin = io.StringIO(reply)
    monkeypatch.setattr(fake_stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stdin", fake_stdin)
    assert confirm_download(QuotaCheck(required_mb=12, available_mb=0), console) is should_continue
    assert "12.00 MB" in output.getvalue() and "0.00 MB" in output.getvalue()
    assert "是否继续下载" in output.getvalue()
    assert ("用户取消下载" in output.getvalue()) is not should_continue


@pytest.mark.parametrize("tty,interactive,input_tty", [(True, False, True), (False, True, True), (True, True, False)])
def test_quota_noninteractive_warns_without_reading(monkeypatch, tty, interactive, input_tty):
    class UnreadableStdin:
        def isatty(self):
            return input_tty

        def readline(self):
            pytest.fail("非交互条件下不得读取输入")

    console, output = terminal(tty=tty)
    monkeypatch.setattr(sys, "stdin", UnreadableStdin())
    assert confirm_download(QuotaCheck(12, None), console, interactive=interactive)
    assert confirm_download(QuotaCheck(12, 12), console, interactive=interactive)
    assert not output.writes
    assert confirm_download(QuotaCheck(12, 6), console, interactive=interactive)
    assert "警告" in output.getvalue() and "6.00 MB" in output.getvalue()
    assert "是否继续下载" not in output.getvalue()


@pytest.mark.parametrize("kind", ["missing", "closed", "no-isatty", "non-callable", "os-error", "value-error", "unsupported"])
def test_quota_unavailable_stdin_warns_without_reading(monkeypatch, kind):
    class InputStream:
        def readline(self):
            pytest.fail("探测失败后不得读取输入")

    class ClosedStream(InputStream):
        closed = True

        def isatty(self):
            pytest.fail("不应探测已关闭的流")

    class BrokenStream(InputStream):
        def isatty(self):
            error = {"os-error": OSError, "value-error": ValueError, "unsupported": io.UnsupportedOperation}[kind]
            raise error("虚构的输入流探测失败")

    if kind == "missing":
        stream = None
    elif kind == "closed":
        stream = ClosedStream()
    elif kind in {"no-isatty", "non-callable"}:
        stream = InputStream()
        if kind == "non-callable":
            stream.isatty = True
    else:
        stream = BrokenStream()

    console, output = terminal()
    monkeypatch.setattr(sys, "stdin", stream)
    assert confirm_download(QuotaCheck(12, 6), console)
    text = output.getvalue()
    assert "警告" in text and "6.00 MB" in text
    assert "是否继续下载" not in text and "探测失败" not in text


@pytest.mark.parametrize("error", [KeyboardInterrupt, OSError])
def test_quota_interactive_read_error_propagates(monkeypatch, error):
    class InterruptedInput(io.StringIO):
        def isatty(self):
            return True

        def readline(self, *args):
            raise error("虚构的读取中断")

    console, output = terminal()
    monkeypatch.setattr(sys, "stdin", InterruptedInput())
    with pytest.raises(error, match="虚构的读取中断"):
        confirm_download(QuotaCheck(12, 6), console)
    assert "是否继续下载" in output.getvalue()


class Timer:
    def __init__(self, deadline, callback, args):
        self.deadline = deadline
        self.callback = callback
        self.args = args
        self.active = True

    def cancel(self):
        self.active = False


class ManualClock:
    def __init__(self):
        self.now = 0.0
        self.timers = []

    def time(self):
        return self.now

    def call_later(self, delay, callback, *args):
        timer = Timer(self.now + delay, callback, args)
        self.timers.append(timer)
        return timer

    @property
    def deadlines(self):
        return [timer.deadline for timer in self.timers if timer.active]

    def move_to(self, time):
        assert time >= self.now
        self.now = time
        for timer in self.timers:
            if timer.active and timer.deadline <= self.now:
                timer.cancel()
                timer.callback(*timer.args)


class ControlledSource:
    """可卡在同一次读取上，不提供任何查询或批次控制方法。"""

    def __init__(self, initial):
        self.calls = []
        self.pending = asyncio.Queue()
        self.pending.put_nowait(initial)
        self.reads = 0
        self.closed = 0

    def publish(self, item):
        self.pending.put_nowait(item)

    async def watch(self, batch_id, *, min_interval=0.25):
        self.calls.append((batch_id, min_interval))
        try:
            while True:
                self.reads += 1
                item = await self.pending.get()
                if item is None:
                    return
                if isinstance(item, Exception):
                    raise item
                yield item
                if item.state in {BatchState.SUCCEEDED, BatchState.FAILED, BatchState.CANCELLED}:
                    return
        finally:
            self.closed += 1


async def dispatch_ready():
    # 只推进已就绪的事件循环回调；所有计时和传输时刻都由场景显式控制。
    for _ in range(6):
        await asyncio.sleep(0)


def frames_for(output, name="同名卷"):
    return [frame for frame in output.writes if name in frame]


def rows_with_estimates(output):
    def estimate(line):
        clean = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", line)
        return "/s" in clean, re.search(r"\d+:\d{2}:\d{2}", clean) is not None

    return [estimate(line) for line in frames_for(output)[-1].splitlines() if "同名卷" in line]


def test_finished_speed_keeps_real_samples_when_other_volumes_continue():
    console, output = terminal()
    clock = ManualClock()
    with download.ProgressRenderer(console, get_time=clock.time) as renderer:
        renderer.update(snapshot(0, 0))
        clock.move_to(0.25)
        renderer.update(snapshot(100, 50))
        clock.move_to(0.5)
        renderer.update(snapshot(300, 100))
        for instant, other in ((0.75, 200), (90, 300)):
            clock.move_to(instant)
            current = snapshot(999, other)
            first, second = current.tasks
            done = replace(first, state=VolumeState.COMPLETED, phase="completed")
            renderer.update(replace(current, tasks=(done, second)))
            line = next(line for line in frames_for(output)[-1].splitlines() if "同名卷" in line)
            # Rich 以最早一个非零增量为时间起点，后 0.5 秒内共传输 899 字节。
            assert "完成" in line and "1.8 kB/s" in line and "0:00:00" in line and "100.0%" in line


@pytest.mark.parametrize("reason", ["instant", "one-sample", "stalled", "discarded", "fallback"])
def test_finished_eta_is_zero_without_inventing_a_speed(reason):
    console, output = terminal()
    clock = ManualClock()
    with download.ProgressRenderer(console, get_time=clock.time) as renderer:
        if reason != "instant":
            renderer.update(snapshot(0))
        if reason in {"stalled", "discarded", "fallback"}:
            clock.move_to(0.25)
            renderer.update(snapshot(20))
            clock.move_to(0.5)
            renderer.update(snapshot(999 if reason == "stalled" else 60))
            assert rows_with_estimates(output)[0][0]
        if reason == "discarded":
            clock.move_to(0.6)
            renderer.update(snapshot(0))
        clock.move_to(2 if reason == "stalled" else 0.75)
        final = snapshot(999, state=BatchState.SUCCEEDED)
        renderer.update(replace(final, tasks=(replace(final.tasks[0], fell_back=reason == "fallback"),)))
    line = next(line for line in frames_for(output)[-1].splitlines() if "同名卷" in line)
    assert "完成" in line and "0:00:00" in line and "?" in line and "/s" not in line


@pytest.mark.parametrize("width", [24, 40, 60, 80, 120])
def test_progress_elides_shared_filename_prefix_before_volume_or_extension(width):
    output = MemoryTerminal()
    console = Console(file=output, force_terminal=True, force_interactive=True, legacy_windows=False, width=width, height=10)
    current = snapshot(123)
    filename = "[Kmoe][" + "很长的书名" * 12 + "][同名卷].epub"
    row = replace(current.tasks[0], filename=filename, phase="downloading")
    asyncio.run(render_batch(SnapshotSource([replace(current, tasks=(row,))]), BATCH, console))
    frame = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", frames_for(output)[0])
    line = next(line for line in frame.splitlines() if "同名卷" in line)
    assert "下载中" in line and cell_len(line) <= width
    assert ("12.3%" if width < 34 else "123/999") in line
    if width >= 40:
        assert "[同名卷].epub" in line and "…" in line


def test_rich_same_name_rows_stay_in_order_through_fallback(monkeypatch):
    console, output = terminal()
    clock = ManualClock()
    monkeypatch.setattr(download, "_clock", lambda: clock)
    live = []
    start = Live.start

    def capture(instance, *args, **kwargs):
        live.append(instance)
        start(instance, *args, **kwargs)

    monkeypatch.setattr(Live, "start", capture)

    def transfer(x, y, *, phase="downloading", total=999):
        value = snapshot(x, y)
        left, right = value.tasks
        return replace(value, tasks=(replace(left, phase=phase, total_bytes=total), replace(right, phase="downloading")))

    async def exercise():
        source = ControlledSource(transfer(100, 400))
        rendering = asyncio.create_task(render_batch(source, BATCH, console))
        await dispatch_ready()
        assert len(frames_for(output)) == 1
        steps = (
            (120, 420, "downloading", 999, [20], False),
            (140, 440, "downloading", 999, [20, 20], True),
            (0, 460, "fallback", None, [], False),
            (0, 480, "downloading", None, [], False),
            (10, 500, "downloading", 999, [10], False),
            (30, 520, "downloading", 999, [10, 20], True),
        )
        for index, (x, y, phase, total, x_samples, x_estimate) in enumerate(steps, 1):
            clock.move_to(index * 0.25)
            source.publish(transfer(x, y, phase=phase, total=total))
            await dispatch_ready()
            frames = frames_for(output)
            assert len(frames) == index + 1  # 实际终端写入：每快照一帧，不含启停。
            x_line, y_line = (line for line in frames[-1].splitlines() if "同名卷" in line)
            assert ("回退中" if phase == "fallback" else "下载中") in x_line and f"{x}/{total if total is not None else '?'}" in x_line
            assert "下载中" in y_line and f"{y}/999" in y_line
            assert rows_with_estimates(output) == [(x_estimate, x_estimate), (index > 1, index > 1)]
            actual_samples = {row.completed: [sample.completed for sample in row._progress] for row in live[0].renderable.tasks}
            assert actual_samples == {x: x_samples, y: [20] * index}
            assert "fixture-task-" not in frames[-1]

        source.publish(snapshot(999, 999, state=BatchState.SUCCEEDED))
        await asyncio.wait_for(rendering, timeout=1)
        assert source.calls == [(BATCH, 0.25)] and source.closed == 1

    asyncio.run(exercise())


def test_rich_idle_resets_and_estimates_expire_per_volume(monkeypatch):
    console, output = terminal()
    clock = ManualClock()
    monkeypatch.setattr(download, "_clock", lambda: clock)
    live = []
    start = Live.start

    def capture(instance, *args, **kwargs):
        live.append(instance)
        start(instance, *args, **kwargs)

    monkeypatch.setattr(Live, "start", capture)

    async def exercise():
        source = ControlledSource(snapshot(0, 0))
        rendering = asyncio.create_task(render_batch(source, BATCH, console))
        await dispatch_ready()
        assert clock.deadlines == [1] and len(frames_for(output)) == 1

        for instant, amounts, expected in (
            (0.25, (10, 10), [(False, False), (False, False)]),
            (0.50, (20, 20), [(True, True), (True, True)]),
            (0.99, (20, 30), [(True, True), (True, True)]),
            (1.26, (20, 40), [(True, True), (True, True)]),
            (1.50, (20, 50), [(False, False), (True, True)]),
        ):
            before = len(frames_for(output))
            clock.move_to(instant)
            source.publish(snapshot(*amounts))
            await dispatch_ready()
            assert len(frames_for(output)) == before + 1
            assert clock.deadlines == [instant + 1]
            assert rows_with_estimates(output) == expected

        progress = live[0].renderable
        assert all(task.speed is not None and task.time_remaining is not None for task in progress.tasks)
        before_read = source.reads
        samples = [tuple(task._progress) for task in progress.tasks]
        amounts = [task.completed for task in progress.tasks]
        before = len(frames_for(output))
        clock.move_to(2.49)
        await dispatch_ready()
        assert len(frames_for(output)) == before
        for count, instant in enumerate((2.50, 3.50), 1):
            clock.move_to(instant)
            await dispatch_ready()
            assert len(frames_for(output)) == before + count and clock.deadlines == [instant + 1]
            assert rows_with_estimates(output) == [(False, False), (False, False)]
            assert [task.completed for task in progress.tasks] == amounts
            assert [tuple(task._progress) for task in progress.tasks] == samples
            assert source.reads == before_read and source.closed == 0

        for instant, amounts, has_estimate in ((3.75, (30, 60), False), (4.00, (40, 70), True)):
            clock.move_to(instant)
            source.publish(snapshot(*amounts))
            await dispatch_ready()
            assert rows_with_estimates(output) == [(has_estimate, has_estimate)] * 2

        source.publish(snapshot(999, 999, state=BatchState.SUCCEEDED))
        await asyncio.wait_for(rendering, timeout=1)
        assert not clock.deadlines and not live[0].is_started
        assert source.calls == [(BATCH, 0.25)] and source.closed == 1

    asyncio.run(exercise())


@pytest.mark.parametrize("timer_first", [True, False])
def test_rich_snapshot_wins_when_idle_timer_expires(monkeypatch, timer_first):
    console, output = terminal()
    clock = ManualClock()
    monkeypatch.setattr(download, "_clock", lambda: clock)

    async def exercise():
        source = ControlledSource(snapshot(5))
        rendering = asyncio.create_task(render_batch(source, BATCH, console))
        await dispatch_ready()
        assert clock.deadlines == [1]
        if timer_first:
            clock.move_to(1)
        source.publish(snapshot(25))
        if not timer_first:
            clock.move_to(1)
        await dispatch_ready()
        frames = frames_for(output)
        assert len(frames) == 2 and "25/999" in frames[-1]
        assert clock.deadlines == [2]

        clock.move_to(2)
        source.publish(snapshot(999, state=BatchState.SUCCEEDED))
        await asyncio.wait_for(rendering, timeout=1)
        frames = frames_for(output)
        assert len(frames) == 4 and all("999/999" in frame for frame in frames[-2:])  # 终态和 Live 退出
        assert not clock.deadlines
        assert source.calls == [(BATCH, 0.25)] and source.closed == 1

    asyncio.run(exercise())


@pytest.mark.parametrize("leave", ["early-end", "source-error", "render-error", "idle-error", "cancel"])
def test_rich_cleans_up_idle_and_observation_on_exit(monkeypatch, leave):
    console, output = terminal()
    clock = ManualClock()
    monkeypatch.setattr(download, "_clock", lambda: clock)
    error = RuntimeError("内部测试异常 fixture-private")
    step = download.ProgressRenderer.update
    refresh = download.ProgressRenderer.refresh

    def update(renderer, value):
        if leave == "render-error" and value.tasks[0].completed_bytes == 50:
            raise error
        step(renderer, value)

    def redraw(renderer):
        if leave == "idle-error" and clock.time() == 1:
            raise error
        refresh(renderer)

    monkeypatch.setattr(download.ProgressRenderer, "update", update)
    monkeypatch.setattr(download.ProgressRenderer, "refresh", redraw)

    async def exercise():
        source = ControlledSource(snapshot(20))
        rendering = asyncio.create_task(render_batch(source, BATCH, console))
        await dispatch_ready()
        assert clock.deadlines == [1] and source.closed == 0 and source.reads == 2
        # 即使旧计时已发出就绪信号，退出也不得在 Rich 关闭前补刷。
        clock.move_to(1)
        if leave == "cancel":
            rendering.cancel()
            with pytest.raises(asyncio.CancelledError):
                await rendering
        elif leave == "early-end":
            source.publish(None)
            await asyncio.wait_for(rendering, timeout=1)
        else:
            if leave != "idle-error":
                source.publish(error if leave == "source-error" else snapshot(50))
            with pytest.raises(RuntimeError) as raised:
                await asyncio.wait_for(rendering, timeout=1)
            assert raised.value is error

        assert len(frames_for(output)) == 2  # 首快照和正常退出 Live 自身的绘制。
        assert not clock.deadlines
        assert source.calls == [(BATCH, 0.25)] and source.closed == 1
        assert "fixture-private" not in output.getvalue()
        assert "\x1b[?25h" in output.getvalue()  # Rich 恢复光标。
        frozen = output.getvalue()
        clock.move_to(10)
        await dispatch_ready()
        assert output.getvalue() == frozen and asyncio.all_tasks() == {asyncio.current_task()}

    asyncio.run(exercise())


def test_log_does_not_start_idle_clock(monkeypatch):
    console, output = terminal()

    def unexpected_clock():
        pytest.fail("日志模式不得申请展示时钟")

    monkeypatch.setattr(download, "_clock", unexpected_clock)

    async def exercise():
        source = ControlledSource(snapshot(20))
        rendering = asyncio.create_task(render_batch(source, BATCH, console, interactive=False))
        await dispatch_ready()
        frozen = output.getvalue()
        assert "20/999" in frozen and source.reads == 2
        await dispatch_ready()
        assert output.getvalue() == frozen
        source.publish(snapshot(999, state=BatchState.SUCCEEDED))
        await asyncio.wait_for(rendering, timeout=1)
        assert source.calls == [(BATCH, 0.25)] and source.closed == 1
        assert output.getvalue().count("999/999") == 1

    asyncio.run(exercise())
