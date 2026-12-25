import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kmdr.engine._downloads import single
from kmdr.engine._runtime import exclusive


@pytest.fixture
def account_file(tmp_path, monkeypatch):
    root = Path(os.environ["KMDR_OFFLINE_ROOT"])
    assert Path.home() == root / "home" and tmp_path.is_relative_to(root)
    assert root.name == os.environ["KMDR_TEST_LOCK_ID"]
    path = tmp_path / ".kmdr"
    monkeypatch.setattr(exclusive, "_config_path", lambda: path)

    def prepare(count=1, *, age=0, vip=False):
        quota = dict(total=200, used=0, reset_day=1, update_at=time.time() - age)
        members = [
            dict(username=name, cookies={"sid": name}, level=1, user_quota=quota, vip_quota=quota if vip else None)
            for name in ("alpha", "beta")[:count]
        ]
        config = dict(username="alpha", cookie={"sid": "alpha"}, cred_pool=members, option={"retry": 0, "dest": str(tmp_path)})
        path.write_text(json.dumps(config), encoding="ascii")
        return path

    return prepare


@pytest.fixture(autouse=True)
def shell(monkeypatch):
    run = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(single, "subprocess", SimpleNamespace(run=run))
    return run
