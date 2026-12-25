"""无终端单流示例：模拟响应体，通过真实写盘路径读取进度。"""

import asyncio
from tempfile import TemporaryDirectory

from kmdr.engine._scheduling.progress import BatchProgress
from kmdr.engine._transfer.files import TransferProgress, write_response
from kmdr.kmoe.models import VolInfo, VolumeType


class Content:
    async def iter_chunked(self, size):
        yield b"abc"
        yield b"def"


async def main():
    volume = VolInfo("v", "无", False, VolumeType.SERIALIZED, 11, "示例卷", 3, 4.0)
    batch = BatchProgress("batch", {"task": volume})
    meter = TransferProgress(batch.reporter("task"))
    meter.start(0, None)
    with TemporaryDirectory() as dest:
        await write_response(Content(), f"{dest}/sample.downloading", 0, 8192, meter.advance)
    task = batch.get_task("task")
    assert task.completed_bytes == 6 and task.total_bytes is None
    return task


if __name__ == "__main__":
    print(asyncio.run(main()))
