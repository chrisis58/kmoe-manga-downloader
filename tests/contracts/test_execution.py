import asyncio
from dataclasses import FrozenInstanceError, replace

import pytest

from examples.offline_components import Downloads
from examples.shared_models import sample_details
from kmdr import engine as api
from kmdr.engine._scheduling.execution import ExecutionContext, VolumeTask


@pytest.mark.parametrize("outcome", ["success", "skipped", "failure", "cancelled"])
@pytest.mark.parametrize("switch", [False, True], ids=["original", "switched"])
def test_interleaved_attempts_use_separate_contexts(outcome, switch):
    async def run():
        details = sample_details()
        accounts = [api.AccountRef(), api.AccountRef()]
        slots = asyncio.Semaphore(2)
        started = {key: asyncio.Event() for key in ("a", "b")}
        release = {key: asyncio.Event() for key in started}
        events = {key: [] for key in started}
        failure = api.BusinessError(51)

        class Interleaved(Downloads):
            async def _download_volume(self, task, context):
                key = task.task_id
                try:
                    async with context.request_slots:
                        started[key].set()
                        await release[key].wait()
                        context.report("传输", task.volume.index, None)
                        if key == "a" and outcome == "failure":
                            raise failure
                        if key == "a" and outcome == "skipped":
                            return api.VolumeResult(task.volume, api.VolumeState.SKIPPED, key, skip_reason=api.SkipReason.EXISTS)
                        context.confirm_usage()
                        return api.VolumeResult(task.volume, api.VolumeState.COMPLETED, key)
                finally:
                    events[key].append((context.account, task.options.retry, "已收尾"))

        def attempt(key, index):
            task = VolumeTask(
                key, f"batch-{key}", details.book, details.volumes[index], key, accounts[index], api.DownloadOptions(retry=index), Interleaved
            )
            context = ExecutionContext(accounts[index], slots, lambda *args: events[key].append(args), lambda: events[key].append("确认"))
            return task, context

        downloader = Interleaved(set(), {})
        dependencies = vars(downloader).copy()
        task_a, context_a = attempt("a", 0)
        task_b, context_b = attempt("b", 1)
        # 换号只换本次尝试的身份及确认出口，仍然执行原任务的卷。
        actual_b = context_b
        if switch:
            actual_b = replace(context_b, account=api.AccountRef(), confirm_usage=lambda: events["b"].append("换号确认"))
            assert actual_b.account is not task_b.account
        assert task_a.volume.name == task_b.volume.name
        a = asyncio.create_task(downloader._download_volume(task_a, context_a))
        b = asyncio.create_task(downloader._download_volume(task_b, actual_b))
        await asyncio.gather(*(event.wait() for event in started.values()))
        if outcome == "cancelled":
            a.cancel()
            with pytest.raises(asyncio.CancelledError):
                await a
        else:
            release["a"].set()
            if outcome == "failure":
                with pytest.raises(api.BusinessError) as caught:
                    await a
                assert caught.value is failure
            else:
                result = await a
                assert result.volume is task_a.volume
                assert result.state is (api.VolumeState.COMPLETED if outcome == "success" else api.VolumeState.SKIPPED)
        assert events["a"][-1] == (accounts[0], 0, "已收尾")
        assert events["a"].count("确认") == int(outcome == "success")
        assert not b.done() and not events["b"]
        release["b"].set()
        result = await b
        assert result.volume is task_b.volume and result.state is api.VolumeState.COMPLETED
        assert task_b.account is context_b.account is accounts[1]
        assert events["b"] == [("传输", 20, None), "换号确认" if switch else "确认", (actual_b.account, 1, "已收尾")]
        with pytest.raises(FrozenInstanceError):
            task_a.account = accounts[1]
        assert vars(downloader) == dependencies

    asyncio.run(asyncio.wait_for(run(), timeout=5))
