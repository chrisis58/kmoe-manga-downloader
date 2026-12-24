"""历史源码尚无引擎进度模块。"""

import os

if "KMDR_BASELINE_SOURCE" in os.environ:
    collect_ignore_glob = ["test_*.py"]
