"""显式用 tests.offline --history <版本> 或 --baseline 运行，绝不导入当前 Engine。"""

import json
import os
import sys
from pathlib import Path

import pytest

from tests.baseline.test_history_config import CODECS, SUPPORTED
from tests.baseline.test_history_config import read_old as read_old
from tests.compat_accounts.vectors import CONFIRMED, VECTORS, old_rewrite


@pytest.fixture
def isolated_history(request):
    revision = os.environ["KMDR_BASELINE_REVISION"]
    root = Path(os.environ["KMDR_OFFLINE_ROOT"])
    assert revision in SUPPORTED and Path.home() == root / "home"
    assert root.name == os.environ["KMDR_TEST_LOCK_ID"]
    source = Path(os.environ["KMDR_BASELINE_SOURCE"])
    assert source == root / "baseline" / "src"
    import kmdr

    assert Path(kmdr.__file__).resolve() == source / "kmdr" / "__init__.py"
    # 在确认隔离的 HOME 和历史包路径后，才让 G1 读取器导入旧配置单例。
    reader = request.getfixturevalue("read_old")
    assert Path(sys.modules["kmdr.core.defaults"].__file__).resolve() == source / "kmdr" / "core" / "defaults.py"
    return revision, reader


@pytest.mark.parametrize("shape", VECTORS)
@pytest.mark.parametrize("codec", CODECS)
def test_actual_old_reader_loads_current_output(isolated_history, shape, codec):
    revision, reader = isolated_history
    assert "kmdr.engine" not in sys.modules
    config = reader(VECTORS[shape], codec)
    assert set(vars(config)) == SUPPORTED[revision]
    assert config.option == {"dest": "C:/离线下载/样本书", "retry": 2}
    assert config.cookie == {"test-token": "fixture-updated"}
    if "base_url" in SUPPORTED[revision]:
        assert config.base_url == (None if shape == "cookie-only" else "https://mock.kmdr.invalid")
    if "cred_pool" in SUPPORTED[revision]:
        if shape != "pool":
            assert config.username is None and config.cred_pool is None
        else:
            (member,) = config.cred_pool
            assert member.username == config.username == "fixture-user" and member.cookies == config.cookie
            assert (member.note, member.order, member.status.value) == ("测试备注", 2, "active")
            assert (member.level, member.nickname, member.quota_remaining) == (4, "fixture-reader", 72)
            assert (member.user_quota.reset_day, member.user_quota.update_at) == (7, 1767225600.0)
            assert getattr(member, "quota_known", None) is (True if revision == "b91410c" else None)


@pytest.mark.parametrize("codec", CODECS)
def test_actual_old_rewrite_drops_confirmation_and_keeps_supported_values(isolated_history, codec):
    revision, reader = isolated_history
    assert "kmdr.engine" not in sys.modules
    original = reader(CONFIRMED, codec)
    assert set(vars(original)) == SUPPORTED[revision]
    # G1 已固定隔离目录及旧模块的 open 编码。重新构造真实旧 Configurer，不取单例中的初始值。
    from kmdr.core import defaults

    writer = type(defaults.Configurer())()
    assert writer.config == original
    writer.update()
    raw = (Path.home() / ".kmdr").read_bytes()
    saved = json.loads(raw.decode(codec))
    assert "_kmdr_confirmed_mirror_origin_v1" not in saved
    assert saved == old_rewrite(revision)
    assert set(saved) == SUPPORTED[revision]
    assert saved["option"] == {"dest": "C:/离线下载/样本书", "retry": 2}
    assert saved["cookie"] == {"test-token": "fixture-updated"}
    if "base_url" in saved:
        assert saved["base_url"] == "https://mock.kmdr.invalid"
    if "cred_pool" in saved:
        (member,) = saved["cred_pool"]
        assert member["username"] == saved["username"] == "fixture-user" and member["cookies"] == saved["cookie"]
        assert (member["note"], member["order"], member["status"]) == ("测试备注", 2, "active")
    assert reader(raw, codec) == original == reader(VECTORS["pool"], codec)
