"""固定 1.x 源码不含终端适配；仅在运行旧快照时排除本目录。"""

import os

if "KMDR_BASELINE_SOURCE" in os.environ:
    collect_ignore_glob = ["test_*.py"]
