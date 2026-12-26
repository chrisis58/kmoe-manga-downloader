"""双进程引导的负测；本文件本身不启动进程。"""

import os
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests import _offline_pair_worker as worker
from tests import offline_mcp_pair, offline_pair
from tests.offline_support import OutsideSandbox


@pytest.mark.parametrize("mcp", [True, False])
def test_worker_can_read_only_its_fixed_node(tmp_path, mcp):
    guard = worker._role_guard(tmp_path / "role", tmp_path / "shared", (), OutsideSandbox, mcp=mcp)
    allowed, blocked = (worker.MCP_NODE, worker.NODE) if mcp else (worker.NODE, worker.MCP_NODE)
    guard("open", (allowed, "r", os.O_RDONLY))
    with pytest.raises(OutsideSandbox):
        guard("open", (blocked, "r", os.O_RDONLY))
    with pytest.raises(OutsideSandbox):
        guard("open", (allowed, "w", os.O_WRONLY))


def test_exit_cannot_stand_in_for_release():
    service = SimpleNamespace(process=SimpleNamespace(stdin=BytesIO(), poll=Mock(return_value=0)), expect=Mock())
    cli = SimpleNamespace(process=SimpleNamespace(stdin=BytesIO()), expect=Mock())
    with pytest.raises(offline_pair.PairError, match="正常释放"):
        offline_mcp_pair.scenario(service, cli, 0)
    assert service.process.stdin.getvalue() == b"serve\nclose\nrelease\n"
    assert cli.process.stdin.getvalue() == b"busy\nbusy\nreopen\n"


@pytest.mark.parametrize("other", ["probe", "crash"])
def test_service_pair_cannot_mix_modes(other):
    with pytest.raises(offline_pair.PairError, match="模式不能混用"):
        offline_pair._run_pair(mcp=True, **{other: True})
