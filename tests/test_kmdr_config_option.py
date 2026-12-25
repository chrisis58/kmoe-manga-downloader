import json
import os
from pathlib import Path

import pytest

from kmdr.frontend.terminal.cli import execute


@pytest.fixture
def target():
    root = Path(os.environ["KMDR_OFFLINE_ROOT"])
    assert Path.home() == root / "home"
    config = root / "home" / ".kmdr"
    previous = config.read_bytes() if config.exists() else None
    try:
        config.write_text('{"option":{}}', encoding="ascii")
        yield config
    finally:
        if previous is not None:
            config.write_bytes(previous)
        else:
            config.unlink(missing_ok=True)


def test_invalid_options(target):
    assert (
        execute(["config", "-s", "other_invalid_arg=other", "dest=some:path:that:does:not:exist", "num_workers=not_a_number", "retry=not_a_number"])
        == 41
    )
    options = json.loads(target.read_bytes())["option"]
    assert options is not None and "other_invalid_arg" not in options


def test_set_options(target, tmp_path):
    callback = "echo '{v.name}' downloaded!"
    assert execute(["config", "-s", f"dest={tmp_path}", "num_workers=4", "retry=5", f"callback={callback}"]) == 0
    assert json.loads(target.read_bytes())["option"] == {"dest": str(tmp_path), "num_workers": 4, "retry": 5, "callback": callback}
