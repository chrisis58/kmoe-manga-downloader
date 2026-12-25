"""由 tests.offline 单独以全新解释器执行，不能与已导入应用的测试合并。"""

import asyncio
import os
import sys
from pathlib import Path


def test_cold_import_and_empty_scope(capsys):
    assert "kmdr" not in sys.modules
    assert Path.home() == Path(os.environ["KMDR_OFFLINE_ROOT"]) / "home"
    config = Path.home() / ".kmdr"
    assert not config.exists()
    forbidden = ("kmdr.core", "kmdr.frontend", "kmdr.main", "kmdr.module", "rich", "aiohttp", "kmdr.kmoe.client")
    forbidden += (
        "kmdr.engine._config.store",
        "kmdr.engine._accounts.store",
        "kmdr.engine._accounts.pool",
        "kmdr.engine._site.gateway",
        "kmdr.engine._site.connection",
    )
    accesses = []

    def watch(event, args):
        if event == "open" and isinstance(args[0], (str, bytes)) and Path(os.fsdecode(args[0])).name == ".kmdr":
            accesses.append(event)

    sys.addaudithook(watch)
    from kmdr import engine as api

    async def exercise():
        before = asyncio.all_tasks()
        async with api.KmdrEngine():
            assert not config.exists()
        assert "kmdr.engine._accounts.manager" not in sys.modules
        assert "kmdr.engine._config.manager" not in sys.modules
        assert "kmdr.engine._site.queries" not in sys.modules
        expected = {
            "DefaultAuthenticator": api.Authenticator,
            "CachedAuthenticator": api.Authenticator,
            "DefaultCataloger": api.Cataloger,
            "DefaultLister": api.Lister,
            "DefaultAccountManager": api.AccountManager,
            "DefaultConfigurer": api.Configurer,
        }
        assert expected.keys() <= set(api.__all__) and expected.keys() <= set(dir(api))
        async with api.KmdrEngine() as engine:
            for name, contract in expected.items():
                cls = getattr(api, name)
                assert issubclass(cls, contract) and cls.__name__ == name
                obj = engine.get(cls)
                assert type(obj) is cls and obj is engine.get(cls)
                assert not any(key for key in vars(obj) if not key.startswith("_"))
        assert asyncio.all_tasks() == before

    asyncio.run(exercise())
    assert not accesses and not config.exists()
    assert not any(name.startswith(forbidden) for name in sys.modules)
    internal = ("EngineContext", "ConfigTarget", "AccountStore", "ConfigStore", "CredentialPool", "KmoeGateway", "query_operation", "select_gateway")
    for name in internal:
        assert name not in api.__all__ and not hasattr(api, name)
    assert capsys.readouterr() == ("", "")
