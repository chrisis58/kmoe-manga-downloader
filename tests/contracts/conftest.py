"""固定 1.x 源码不含新契约；仅在指定历史快照时排除本目录，不影响旧用例。"""

import os

if "KMDR_BASELINE_SOURCE" in os.environ:
    collect_ignore_glob = ["test_*.py"]
