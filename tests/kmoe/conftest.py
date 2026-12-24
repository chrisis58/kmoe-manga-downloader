"""固定 1.x 快照不包含独立协议包；仅为历史回归排除新用例。"""

import os

if "KMDR_BASELINE_SOURCE" in os.environ:
    collect_ignore_glob = ["test_*.py"]
