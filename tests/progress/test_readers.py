import asyncio

import pytest

from kmdr.engine._scheduling.progress import BatchProgress
from kmdr.engine.views import BatchState, BatchSummary, VolumeResult, VolumeState
from kmdr.kmoe.models import VolInfo, VolumeType


@pytest.mark.parametrize("count", [0, 2])
def test_readers(count):
    async def check():
        volumes = {i: VolInfo(i, "无", False, VolumeType.SERIALIZED, 11, "同名", 3, 4.0) for i in "abcd"}
        batch = BatchProgress("b", volumes)
        readers = [batch.subscribe() for _ in range(count)]
        for reader in readers:
            assert await reader.__anext__() == batch.snapshot()
        a = batch.reporter("a")
        a("downloading", 1, 2)
        batch.reporter("b")("https://invalid.test/SENTINEL", 7, None)
        a("downloading", 2, 2)
        assert batch.get_task("b").completed_bytes == 7
        assert "SENTINEL" not in repr(batch.snapshot())
        assert batch.snapshot().summary == BatchSummary(4)
        for key, state in zip(volumes, (VolumeState.COMPLETED, VolumeState.SKIPPED, VolumeState.FAILED, VolumeState.CANCELLED)):
            batch.settle(VolumeResult(volumes[key], state, key))
        batch.settle(VolumeResult(volumes["a"], VolumeState.FAILED, "a"))
        a("retrying", 0, None)
        assert batch.get_task("a").completed_bytes == 2
        result = batch.finish(BatchState.FAILED)
        assert result.summary == BatchSummary(4, 1, 1, 1, 1)
        for reader in readers:
            assert [s async for s in reader] == [batch.snapshot()]
        assert batch.snapshot().result == result

    asyncio.run(check())
