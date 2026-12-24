"""仅在固定 1.x 快照时排除新网关用例，不影响原用例。"""

import os

if "KMDR_BASELINE_SOURCE" in os.environ:
    collect_ignore_glob = ["test_*.py"]
