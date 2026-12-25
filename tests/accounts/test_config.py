import asyncio
import json
from dataclasses import FrozenInstanceError

import pytest

from kmdr.engine import BusinessError, KmdrEngine, Notice
from kmdr.engine._accounts.credentials import CredentialSnapshot
from kmdr.engine._config import store as storage


@pytest.mark.parametrize("shape", ["cookie-only", "mirror", "pool"])
@pytest.mark.parametrize("encoding", ["utf-8", "gbk"])
def test_recognised_history_is_not_rewritten_on_read(target, sample, shape, encoding):
    original = sample(f"{shape}.{encoding}")
    target.write_bytes(original)

    async def run():
        async with KmdrEngine() as engine:
            config = await engine._context.config()
            assert config.login.cookies == {"test-token": "fake-only"}
            assert config.base_url == ("https://kxx.moe" if shape == "cookie-only" else "https://mock.kmdr.invalid")
            if shape == "pool":
                (record,) = config.members
                assert record.username == config.login.username == "fixture-user"
                assert record.quota_known and record.quota_remaining == 16
                assert record.order == 2 and record.note == "测试备注"
            else:
                assert config.login.username is None and not config.members
        assert target.read_bytes() == original

    asyncio.run(run())


def test_western_locale_does_not_silently_reinterpret_legacy_text(monkeypatch):
    # Windows 英文环境中 CP1252 能将部分中文历史样本解成另一份合法 JSON。
    monkeypatch.setattr(storage.locale, "getpreferredencoding", lambda _do_setlocale: "cp1252")
    with pytest.raises(ValueError, match="歧义"):
        storage._decode('{"option":{"dest":"中"}}'.encode("gbk"))
    assert storage._decode(b'{"option":{"dest":"caf\xe9"}}')["option"]["dest"] == "café"


@pytest.mark.parametrize("name", ["ambiguous", "damaged-json", "damaged-encoding"])
def test_unreliable_config_never_falls_back_to_defaults(target, sample, name):
    original = sample(name)
    target.write_bytes(original)

    async def run():
        async with KmdrEngine() as engine:
            with pytest.raises(BusinessError) as failed:
                await engine._context.accounts()
            assert failed.value.code == 11 and failed.value.__context__ is None
            assert "原配置未覆盖" in failed.value.hint
        assert target.read_bytes() == original

    asyncio.run(run())


@pytest.mark.parametrize("raw", [b"", b"[]", b'{"cookie": 0}', b'{"cookie":{},"cookie":null}', b'{"cred_pool":[{}]}', b'{"cred_pool":[null]}'])
def test_damaged_structure_is_not_an_empty_configuration(target, raw):
    target.write_bytes(raw)

    async def run():
        async with KmdrEngine() as engine:
            with pytest.raises(BusinessError) as failed:
                await engine._context.config()
            assert failed.value.code == 11
        assert target.read_bytes() == raw

    asyncio.run(run())


def test_first_use_and_target_check_before_replace(target, monkeypatch):
    async def run():
        async with KmdrEngine() as engine:
            assert not target.exists()
            locked = engine._context.target
            config = await engine._context.config()
            original = target.read_bytes()
            assert json.loads(original) == dict.fromkeys(("option", "base_url", "username", "cookie", "cred_pool"))
            config.stage_login(CredentialSnapshot({"test-token": "fixture-changed"}))
            checks = []
            check = type(locked).check

            def changed(self):
                checks.append(self)
                if len(checks) > 1:
                    raise BusinessError(11)
                check(self)

            with monkeypatch.context() as override:
                override.setattr(type(locked), "check", changed)
                assert await config.save() == (Notice.SAVE_FAILED,)
                assert checks == [locked, locked] and target.read_bytes() == original
                assert [p for p in target.parent.iterdir() if p.is_file()] == [target]
        assert json.loads(target.read_bytes())["cookie"] == {"test-token": "fixture-changed"}
        with pytest.raises(BusinessError):
            config.stage_login(None)

    asyncio.run(run())


def test_persistent_values_and_refs_are_not_write_handles(target, sample):
    target.write_bytes(sample("pool.utf-8"))
    raw = {"test-token": "fixture-secret"}
    snapshot = CredentialSnapshot(raw)
    raw.clear()
    assert snapshot.cookies == {"test-token": "fixture-secret"}
    assert "fixture-secret" not in repr(snapshot)

    async def run():
        async with KmdrEngine() as engine:
            config = await engine._context.config()
            store = await engine._context.accounts()
            for value in (store.snapshot(store.current()), config.login, *config.members):
                with pytest.raises(TypeError):
                    value.cookies["test-token"] = "other"
                with pytest.raises(FrozenInstanceError):
                    value.user_quota.used = 50
                with pytest.raises(FrozenInstanceError):
                    value.order = 9
            assert "fake-only" not in repr((config, config.members, store, store.current(), store.view(store.current())))

    asyncio.run(run())


def test_save_uses_locked_target_and_sibling_temporary_file(target, sample, monkeypatch):
    target.write_bytes(sample("pool.gbk"))
    replaced = []
    replace = storage.os.replace

    def record(src, dst):
        replaced.append((src.parent, dst))
        return replace(src, dst)

    async def run():
        async with KmdrEngine() as engine:
            locked = engine._context.target
            config = await engine._context.config()
            monkeypatch.setattr(storage.os, "replace", record)
            config.stage_login(None)
            assert not await config.save()
        assert replaced == [(locked.path.parent, locked.path)]
        payload = target.read_bytes()
        assert payload.isascii() and json.loads(payload.decode("gbk")) == json.loads(payload.decode("utf-8"))
        assert json.loads(payload)["option"]["dest"] == "C:/离线下载/样本书"

    asyncio.run(run())
