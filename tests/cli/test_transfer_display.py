"""只消费虚构的公开快照；日志和 Rich 进度都不能依赖逐个传输事件。"""

import asyncio
from dataclasses import replace
from io import StringIO

import pytest
from rich.console import Console

from kmdr.engine import BatchResult, BatchSnapshot, BatchState, BatchSummary, Notice, SkipReason, VolumeResult, VolumeState, VolumeTaskSnapshot
from kmdr.frontend.terminal.commands import wait_batch
from kmdr.frontend.terminal.download import render_batch
from kmdr.frontend.terminal.output import Terminal
from kmdr.kmoe.models import VolInfo, VolumeType

VOLUME = VolInfo("fixture", "hidden-extra", False, VolumeType.VOLUME, 1, "[red]卷甲", 1, 2)
FILE = "[Kmoe][虚构][red]卷甲.epub"
TASK = VolumeTaskSnapshot("task-one", "batch", VOLUME, VolumeState.RUNNING, "downloading", 500_000, 2_000_000, filename=FILE)


class Output(StringIO):
    def __init__(self):
        super().__init__()
        self.frames = []

    def write(self, text):
        self.frames.append(text)
        return super().write(text)


def terminal(tty):
    return Console(
        file=Output(), force_interactive=tty, force_terminal=tty, legacy_windows=False, color_system=None, width=160, height=2, log_path=False
    )


def running(*rows):
    return BatchSnapshot("batch", BatchState.RUNNING, BatchSummary(len(rows)), rows)


def finished(*rows):
    counts = BatchSummary(len(rows), completed=len(rows))
    results = tuple(VolumeResult(row.volume, VolumeState.COMPLETED, row.task_id, warnings=(*row.notices, Notice.CALLBACK_FAILED)) for row in rows)
    final = BatchResult("batch", BatchState.SUCCEEDED, results, counts)
    tasks = tuple(
        replace(row, state=result.state, phase="completed", result=result, completed_bytes=row.total_bytes) for row, result in zip(rows, results)
    )
    return BatchSnapshot("batch", final.state, counts, tasks, result=final)


@pytest.mark.parametrize("tty", [True, False])
@pytest.mark.parametrize("shared", [True, False])
def test_task_notices_are_immediate_deduplicated_and_not_hidden_by_short_window(tty, shared):
    console = terminal(tty)
    output = console.file
    seen = set() if shared else None
    first = replace(TASK, notices=(Notice.ACCOUNT_EXPIRED,))
    second = replace(first, task_id="task-two", notices=(Notice.ACCOUNT_EXPIRED, Notice.QUOTA_REJECTED))
    final = finished(first, second)

    class Source:
        async def watch(self, batch_id):
            for snapshot in (running(first, second), running(first, second), final):
                before = len(output.frames)
                yield snapshot
                if tty:
                    # 同一快照的告警与重绘合成一次实际终端写入，不逐条刷新 Live。
                    assert len(output.frames) == before + 1
                text = output.getvalue()
                assert text.count(f"{VOLUME.name}：{Notice.ACCOUNT_EXPIRED.value}") == 2
                assert text.count(f"{VOLUME.name}：{Notice.QUOTA_REJECTED.value}") == 1
                if shared:
                    assert (second.task_id, Notice.QUOTA_REJECTED) in seen
                if snapshot is not final:
                    assert Notice.CALLBACK_FAILED.value not in text

    assert asyncio.run(render_batch(Source(), "batch", console, shown_warnings=seen)) is final.result
    text = output.getvalue()
    assert text.count(Notice.CALLBACK_FAILED.value) == 2 and text.count(Notice.ACCOUNT_EXPIRED.value) == 2
    assert "hidden-extra" not in text and "task-one" not in text and "task-two" not in text
    if shared:
        assert seen == {(row.task_id, warning) for row in final.tasks for warning in row.result.warnings}


@pytest.mark.parametrize("tty", [True, False])
def test_direct_terminal_snapshot_respects_previously_shown_warning(tty):
    console = terminal(tty)
    value = finished(replace(TASK, notices=(Notice.REFRESH_FAILED, Notice.QUOTA_REJECTED)))
    seen = {(TASK.task_id, Notice.REFRESH_FAILED)}

    class Source:
        async def watch(self, batch_id):
            yield value

    assert asyncio.run(render_batch(Source(), "batch", console, shown_warnings=seen)) is value.result
    text = console.file.getvalue()
    assert Notice.REFRESH_FAILED.value not in text
    assert text.count(Notice.CALLBACK_FAILED.value) == text.count(Notice.QUOTA_REJECTED.value) == 1
    assert len(seen) == 3


@pytest.mark.parametrize("interrupted", [True, False])
def test_wait_only_supplements_warnings_missing_from_observation(interrupted):
    console = terminal(False)
    row = replace(TASK, notices=(Notice.ACCOUNT_EXPIRED,))
    final = finished(row)

    class Source:
        async def watch(self, batch_id):
            yield running(row)
            if interrupted:
                raise RuntimeError("hidden-watch-error")
            yield final

        async def wait(self, batch_id):
            text = console.file.getvalue()
            assert Notice.ACCOUNT_EXPIRED.value in text
            assert (Notice.CALLBACK_FAILED.value in text) is not interrupted
            return final.result

    assert asyncio.run(wait_batch(Source(), "batch", Terminal(console, False))) is final.result
    text = console.file.getvalue()
    assert text.count(Notice.ACCOUNT_EXPIRED.value) == text.count(Notice.CALLBACK_FAILED.value) == 1
    assert text.count("批次已完成") == 1 and "hidden-watch-error" not in text


@pytest.mark.parametrize("terminal_only", [True, False])
def test_log_shows_progress_and_merged_transfer_feedback_once(terminal_only):
    console = terminal(False)
    midway = replace(TASK, completed_parts=(3,), phase="retrying", retry_count=1, retries_left=3)
    complete = replace(midway, completed_parts=(3, 1, 2), retry_count=4, retries_left=1, fell_back=True)
    final = finished(complete)

    class Source:
        async def watch(self, batch_id):
            if not terminal_only:
                yield running(replace(TASK, state=VolumeState.QUEUED, phase="waiting", completed_bytes=0, total_bytes=None))
                assert "开始下载" not in console.file.getvalue()
                yield running(TASK)
                yield running(midway)
                yield running(midway)
                yield running(replace(complete, phase="fallback", total_bytes=None))
                yield running(replace(complete, phase="publishing"))
            yield final

    assert asyncio.run(render_batch(Source(), "batch", console)) is final.result
    text = console.file.getvalue()
    assert text.count(f"开始下载：{FILE}") == 1
    assert text.count("分片 3 已完成") == text.count("分片 1 已完成") == text.count("分片 2 已完成") == 1
    assert text.index("分片 3") < text.index("分片 1") < text.index("分片 2")
    assert text.count("累计重试 4 次") == text.count("剩余 1 次") == text.count("回退到单流") == 1
    assert "累计重试 2 次" not in text and "累计重试 3 次" not in text
    assert text.count("100.0%") == 1 and "2.0 MB / 2.0 MB" in text
    assert text.count("批次已完成") == 1 and text.count(Notice.CALLBACK_FAILED.value) == 1
    if not terminal_only:
        assert "25.0%" in text and "500.0 kB / 2.0 MB" in text and "总量未知" in text
        assert text.count("累计重试 1 次") == text.count("剩余 3 次") == 1
        assert all(phase in text for phase in ("等待中", "下载中", "重试中", "回退中", "保存中"))
    assert all(phase not in text for phase in ("waiting", "downloading", "retrying", "fallback", "publishing", "completed"))


def test_log_does_not_print_unknown_phases_or_interpret_filename_controls():
    console = terminal(False)
    row = replace(TASK, filename=FILE + "\x1b[2J", phase="private-phase", total_bytes=None)

    class Source:
        async def watch(self, batch_id):
            yield running(row, replace(row, task_id="task-two"))

    asyncio.run(render_batch(Source(), "batch", console))
    text = console.file.getvalue()
    assert "private-phase" not in text and "\x1b[2J" not in text and "hidden-extra" not in text
    assert text.count(FILE) == text.count("处理中") == 2 and "%" not in text


@pytest.mark.parametrize("verbose", [True, False])
def test_live_details_survive_merged_phases_and_do_not_repeat(verbose):
    console = terminal(True)
    row = replace(TASK, completed_parts=(3, 1), retry_count=3, retries_left=1, fell_back=True)
    final = finished(row)

    class Source:
        async def watch(self, batch_id):
            yield running(row)
            yield running(row)
            yield final

        async def wait(self, batch_id):
            return final.result

    asyncio.run(wait_batch(Source(), "batch", Terminal(console, True, verbose)))
    text = console.file.getvalue()
    assert "进度展示已停止" not in text and text.count(Notice.CALLBACK_FAILED.value) == 1
    for label in ("分片 3 已完成", "分片 1 已完成", "累计重试 3 次", "剩余 1 次", "回退到单流"):
        assert text.count(label) == int(verbose)


def test_wait_explains_only_skips_that_happened_after_submission():
    console = terminal(False)
    late = VolumeResult(VOLUME, VolumeState.SKIPPED, TASK.task_id, skip_reason=SkipReason.EXISTS, filename=FILE)
    early = replace(late, task_id=None, filename="earlier.epub")

    class Source:
        async def wait(self, batch_id):
            return BatchResult(batch_id, BatchState.SUCCEEDED, (early, late), BatchSummary(2, skipped=2))

    asyncio.run(wait_batch(Source(), "batch", Terminal(console, False), show_progress=False))
    text = console.file.getvalue()
    assert text.count(f"{FILE} 已经存在，已跳过") == 1 and "earlier.epub" not in text and "跳过 2" in text
