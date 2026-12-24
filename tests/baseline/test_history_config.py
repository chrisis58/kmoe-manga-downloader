"""1.5：在隔离主目录实际执行不同 1.x 快照的 Configurer 读取逻辑。"""

import builtins
import json
import os
import sys
from pathlib import Path
from types import ModuleType

import pytest

FIXTURES = Path(__file__).with_name("fixtures") / "config"
CODECS = ("utf-8", "gbk")
SUPPORTED = {
    "v1.0.0": {"option", "cookie"},
    "v1.2.5": {"option", "cookie", "base_url"},
    "v1.3.0": {"option", "cookie", "base_url", "username", "cred_pool"},
    "b91410c": {"option", "cookie", "base_url", "username", "cred_pool"},
}


def decode_json_candidates(data):
    """只用原始字节尝试两种严格解码，随后解析 JSON，不依据文件名猜测。"""
    candidates = {}
    for codec in CODECS:
        try:
            candidates[codec] = json.loads(data.decode(codec, errors="strict"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
    return candidates


@pytest.fixture
def read_old(monkeypatch):
    if os.environ["KMDR_BASELINE_REVISION"] == "v1.0.0":
        # 仅旧网络帮助模块 import 此类型；配置读取不应创建它，无需安装历史 HTTP 依赖。
        requests = ModuleType("requests")

        def no_session():
            pytest.fail("历史配置读取不应创建 HTTP 会话")

        requests.Session = no_session
        monkeypatch.setitem(sys.modules, "requests", requests)

    from kmdr.core import defaults

    # 绕过单例缓存；实际构造函数、旧字段映射和 JSON 读取保持不变。
    reader = type(defaults.Configurer())
    filename = Path.home() / ".kmdr"
    original = filename.read_bytes()

    def read(content, codec):
        filename.write_bytes(content)

        def open_using_locale(file, *args, **kwargs):
            assert Path(file) == filename
            assert "encoding" not in kwargs  # 旧版依靠系统默认，不自动猜测两个编码。
            return builtins.open(file, *args, **kwargs, encoding=codec)

        monkeypatch.setattr(defaults, "open", open_using_locale, raising=False)
        return reader().config

    try:
        yield read
    finally:
        filename.write_bytes(original)


@pytest.mark.parametrize("shape", ["cookie-only", "mirror", "pool"])
@pytest.mark.parametrize("expected_codec", CODECS)
def test_versioned_config_bytes_and_supported_fields(read_old, shape, expected_codec):
    version = os.environ["KMDR_BASELINE_REVISION"]
    data = (FIXTURES / f"{shape}.{expected_codec}.bin").read_bytes()
    assert not data.isascii()
    candidates = decode_json_candidates(data)
    assert len(candidates) == 1, f"正例必须只有一种严格解码后的有效 JSON：{list(candidates)}"
    ((codec, decoded),) = candidates.items()
    assert codec == expected_codec  # 在确定唯一候选后，才核对样本标注。
    if codec == "utf-8":
        paired = (FIXTURES / f"{shape}.gbk.bin").read_bytes()
        assert decode_json_candidates(paired) == {"gbk": decoded}
    config = read_old(data, codec)
    assert set(vars(config)) == SUPPORTED[version]
    assert config.option == {"dest": "C:/离线下载/样本书", "retry": 2}
    assert config.cookie == {"test-token": "fake-only"}
    if "base_url" in SUPPORTED[version]:
        assert config.base_url == (None if shape == "cookie-only" else "https://mock.kmdr.invalid")
    if "cred_pool" in SUPPORTED[version]:
        if shape != "pool":
            assert config.username is None and config.cred_pool is None
        else:
            assert config.username == "fixture-user"
            (cred,) = config.cred_pool
            assert (cred.username, cred.note, cred.order, cred.status.value) == ("fixture-user", "测试备注", 2, "active")
            assert cred.cookies == config.cookie and cred.quota_remaining == 16
            assert getattr(cred, "quota_known", None) is (True if version == "b91410c" else None)

    # 面向后续写回验证：同一结构改用 JSON Unicode 转义时，共有字段可读回。
    escaped = json.dumps(decoded, ensure_ascii=True).encode("ascii")
    assert decode_json_candidates(escaped) == dict.fromkeys(CODECS, decoded)
    assert read_old(escaped, "utf-8") == read_old(escaped, "gbk") == config


def test_conflicting_decodings_are_distinguishable(read_old):
    data = (FIXTURES / "ambiguous.bin").read_bytes()
    candidates = decode_json_candidates(data)
    assert candidates.keys() == set(CODECS)
    assert candidates["utf-8"] != candidates["gbk"]
    for codec, expected_path in zip(CODECS, ("x/é", "x/茅")):
        decoded = candidates[codec]
        assert decoded["option"]["dest"] == expected_path
        loaded = read_old(data, codec)
        assert loaded.option == decoded["option"]
        assert loaded.cookie == decoded["cookie"] == {"test-token": "fake-only"}


@pytest.mark.parametrize("codec", CODECS)
@pytest.mark.parametrize(("sample", "error"), [("damaged-json", json.JSONDecodeError), ("damaged-encoding", UnicodeDecodeError)])
def test_historical_reader_rejects_broken_bytes_without_replacing_file(read_old, codec, sample, error):
    data = (FIXTURES / f"{sample}.bin").read_bytes()
    assert decode_json_candidates(data) == {}
    with pytest.raises(error):
        read_old(data, codec)
    assert (Path.home() / ".kmdr").read_bytes() == data
