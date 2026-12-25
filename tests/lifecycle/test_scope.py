import asyncio
import os
import threading
from abc import ABC, ABCMeta, abstractmethod
from pathlib import Path

import pytest

from kmdr import engine as api
from kmdr.engine._runtime import engine as _engine
from kmdr.engine._runtime import exclusive as _exclusive

pytestmark = pytest.mark.usefixtures("isolated_target")


@api.component
class Example(api.Authenticator):
    async def authenticate(self, request):
        return api.AuthResult(api.AccountRef(), api.Verification.CACHED, api.AccountView("fixture", "active", None))


def test_get_is_synchronous_loop_local_and_cache_is_per_concrete_class():
    calls = []

    @api.component
    class Counter(api.Component):
        def __init__(self, context):
            calls.append(asyncio.get_running_loop())
            self._dep = context.get(Example)

    @api.component
    class Another(Counter):
        pass

    async def obtain(engine):
        return engine.get(Counter)

    async def exercise():
        scope = api.KmdrEngine()
        with pytest.raises(api.BusinessError):
            scope.get(Counter)
        async with scope as engine:
            assert not calls and engine is scope
            components = await asyncio.gather(*(obtain(engine) for _ in range(12)))
            first = components[0]
            assert all(obj is first for obj in components)
            assert first._dep is engine.get(Another)._dep is engine.get(Example)
            assert calls == [asyncio.get_running_loop()] * 2
            with pytest.raises(api.BusinessError):
                await asyncio.to_thread(engine.get, Counter)
            with pytest.raises(api.BusinessError):
                await asyncio.to_thread(lambda: asyncio.run(obtain(engine)))
            assert not hasattr(engine, "context") and not hasattr(engine.get(Example), "context")
        with pytest.raises(api.BusinessError):
            scope.get(Counter)
        await scope.__aexit__(None, None, None)
        async with api.KmdrEngine() as restarted:
            assert restarted.get(Counter) is not first and restarted.get(Example) is not first._dep
        assert len(calls) == 3

    asyncio.run(exercise())


def test_get_rejects_abstract_inherited_unmarked_and_noncomponents():
    @api.component
    class Abstract(api.Component, ABC):
        @abstractmethod
        def run(self): ...

    class Unmarked(api.Component):
        pass

    class Inherited(Example):
        pass

    @api.component
    class Suspends(api.Component):
        async def __init__(self, context): ...

    async def exercise():
        with pytest.raises(TypeError):
            api.component(str)
        async with api.KmdrEngine() as engine:
            for invalid in (Abstract, Unmarked, Inherited, Suspends, api.Authenticator, str, Example(), None):
                with pytest.raises(api.BusinessError) as rejected:
                    engine.get(invalid)
                assert rejected.value.code == 11

    asyncio.run(exercise())


def test_constructor_failure_and_dependency_cycle_never_publish_incomplete_instances():
    attempts = []
    cycle = True

    @api.component
    class Retry(api.Component):
        def __init__(self):
            attempts.append(self)
            if len(attempts) == 1:
                raise TypeError("首次构造失败")

    @api.component
    class Left(api.Component):
        def __init__(self, context):
            self._right = context.get(Right)

    @api.component
    class Right(api.Component):
        def __init__(self, context):
            if cycle:
                context.get(Left)

    async def exercise():
        nonlocal cycle
        async with api.KmdrEngine() as engine:
            with pytest.raises(TypeError, match="首次构造失败"):
                engine.get(Retry)
            assert len(attempts) == 1
            assert engine.get(Retry) is engine.get(Retry) is attempts[1]
            assert len(attempts) == 2
            with pytest.raises(api.BusinessError):
                engine.get(Left)
            cycle = False
            assert engine.get(Left)._right is engine.get(Right)

    asyncio.run(exercise())


class SameTag(ABCMeta):
    def __eq__(cls, other):
        return isinstance(other, SameTag) and cls.tag == other.tag

    def __hash__(cls):
        return hash(cls.tag)


@pytest.mark.parametrize("reverse", [False, True], ids=["search-first", "followed-first"])
def test_identity_cache_preserves_equal_cataloger_implementations(reverse):
    built = []

    class Books(api.Cataloger, metaclass=SameTag):
        tag = "books"

        def __init__(self, context):
            built.append(type(self).__name__)

    @api.component
    class Search(Books):
        async def catalog(self, request, auth):
            return api.CatalogPage((), page=1)

    @api.component
    class Followed(Books):
        async def catalog(self, request, auth):
            return api.CatalogPage((), page=2)

    assert Search is not Followed and Search == Followed and hash(Search) == hash(Followed)

    async def exercise():
        async with api.KmdrEngine() as engine:
            first, second = (Followed, Search) if reverse else (Search, Followed)
            one, two = engine.get(first), engine.get(second)
            pages = await asyncio.gather(
                engine.get(Search).catalog(api.CatalogRequest("示例"), None),
                engine.get(Followed).catalog(api.CatalogRequest(), None),
            )
            assert [page.page for page in pages] == [1, 2]
            assert type(one) is first and type(two) is second
            assert one is engine.get(first) and two is engine.get(second) and one is not two
            assert built == [first.__name__, second.__name__]

    asyncio.run(exercise())


@pytest.mark.parametrize("cycle", [False, True], ids=["equal-only", "true-cycle"])
def test_identity_cycle_detection_reaches_equal_dependency_and_retries(cycle):
    built = []

    @api.component
    class Inner(api.Component, metaclass=SameTag):
        tag = "books"

        def __init__(self, context):
            built.append("inner")
            if cycle:
                context.get(Outer)

    @api.component
    class Outer(api.Component, metaclass=SameTag):
        tag = "books"

        def __init__(self, context):
            built.append("outer")
            self._inner = context.get(Inner)

    async def exercise():
        nonlocal cycle
        async with api.KmdrEngine() as engine:
            if cycle:
                with pytest.raises(api.BusinessError) as error:
                    engine.get(Outer)
                assert error.value.code == 11 and built == ["outer", "inner"]
                cycle = False
                built.clear()
            outer = engine.get(Outer)
            assert outer._inner is engine.get(Inner) and outer is engine.get(Outer)
            assert built == ["outer", "inner"]

    asyncio.run(exercise())


def test_identity_cache_accepts_unhashable_class_and_retries_failed_constructor():
    attempts = []

    class Unhashable(ABCMeta):
        __hash__ = None

        def __eq__(cls, other):
            raise AssertionError("缓存与构造检查不应比较类的值")

    @api.component
    class Retry(api.Component, metaclass=Unhashable):
        def __init__(self, context):
            attempts.append(self)
            if len(attempts) == 1:
                raise LookupError("首次失败")

    async def exercise():
        async with api.KmdrEngine() as engine:
            with pytest.raises(LookupError, match="首次失败"):
                engine.get(Retry)
            assert len(attempts) == 1
            assert engine.get(Retry) is engine.get(Retry) is attempts[1]
            assert len(attempts) == 2

    asyncio.run(exercise())


@pytest.mark.parametrize("entry", ["new-no-arg", "meta-no-arg", "new-context", "optional", "positional", "no-arg"])
def test_constructor_entry_controls_injection_without_comparing_classes(entry):
    calls = []

    class NoEquality(ABCMeta):
        __hash__ = None

        def __eq__(cls, other):
            raise AssertionError("检查构造签名时不应比较类的值")

    class Books(api.Cataloger, metaclass=NoEquality):
        async def catalog(self, request, auth):
            return api.CatalogPage((), page=7)

    @api.component
    class NoArgNew(Books):
        def __new__(cls):
            calls.append(None)
            return super().__new__(cls)

    class NoArgMeta(NoEquality):
        def __call__(cls):
            calls.append(None)
            return super().__call__()

    @api.component
    class NoArgCall(Books, metaclass=NoArgMeta):
        pass

    @api.component
    class ContextNew(Books):
        __init__ = object.__init__

        def __new__(cls, ctx):
            calls.append(ctx)
            return super().__new__(cls)

    @api.component
    class OptionalInit(Books):
        def __init__(self, context=None):
            calls.append(context)

    class PositionalBase(Books):
        def __init__(self, context, /):
            calls.append(context)

    @api.component
    class PositionalInit(PositionalBase):
        pass

    @api.component
    class NoArgInit(Books):
        def __init__(self):
            calls.append(None)

    cls, inject = {
        "new-no-arg": (NoArgNew, False),
        "meta-no-arg": (NoArgCall, False),
        "new-context": (ContextNew, True),
        "optional": (OptionalInit, True),
        "positional": (PositionalInit, True),
        "no-arg": (NoArgInit, False),
    }[entry]

    async def exercise():
        async with api.KmdrEngine() as engine:
            obj = engine.get(cls)
            assert type(obj) is cls and obj is engine.get(cls)
            assert (await obj.catalog(api.CatalogRequest(), None)).page == 7
            assert len(calls) == 1 and calls[0] is (engine._context if inject else None)

    asyncio.run(exercise())


def test_constructor_internal_type_error_never_retries_without_context():
    calls = []

    @api.component
    class Retry(api.Component):
        def __init__(self, context=None):
            calls.append(context)
            if len(calls) == 1:
                raise TypeError("内部异常")

    async def exercise():
        async with api.KmdrEngine() as engine:
            with pytest.raises(TypeError, match="内部异常"):
                engine.get(Retry)
            assert len(calls) == 1 and calls[0] is engine._context
            assert engine.get(Retry) is engine.get(Retry)
            assert len(calls) == 2 and calls[1] is engine._context

    asyncio.run(exercise())


def test_canonical_target_competes_before_context_creation(isolated_target, monkeypatch):
    created = []
    original = _engine.EngineContext

    def record(target):
        created.append(target.path)
        return original(target)

    monkeypatch.setattr(_engine, "EngineContext", record)

    async def exercise():
        async with api.KmdrEngine() as first:
            obj = first.get(Example)
            assert not isolated_target.exists()
            source = Path(os.path.relpath(isolated_target))
            if os.name == "nt":
                source = source.with_name(".KMDR")
            monkeypatch.setattr(_exclusive, "_config_path", lambda: source)
            for contender in (first, api.KmdrEngine()):
                with pytest.raises(api.ConfigInUseError) as caught:
                    async with contender:
                        pytest.fail("同一目标重复进入")
                assert caught.value.code == 14
            assert created == [isolated_target] and not isolated_target.exists()
            other = isolated_target.with_name("another.json")
            monkeypatch.setattr(_exclusive, "_config_path", lambda: other)
            async with api.KmdrEngine() as second:
                assert second.get(Example) is not obj and first.get(Example) is obj
            assert created == [isolated_target, other] and not other.exists()
        assert not isolated_target.exists() and not (Path.home() / ".kmdr.lock").exists()

    asyncio.run(exercise())


def test_initialization_failure_body_error_and_restart_do_not_leak(isolated_target, monkeypatch):
    def fail(target):
        raise RuntimeError("注入上下文构造失败")

    async def exercise():
        with monkeypatch.context() as change:
            change.setattr(_engine, "EngineContext", fail)
            with pytest.raises(RuntimeError, match="上下文构造失败"):
                await api.KmdrEngine().__aenter__()
        with pytest.raises(LookupError):
            async with api.KmdrEngine():
                raise LookupError()
        async with api.KmdrEngine():
            assert not isolated_target.exists()
        monkeypatch.setattr(_exclusive, "_config_path", lambda: isolated_target / "private-demo" / "config")
        with pytest.raises(api.BusinessError) as error:
            await api.KmdrEngine().__aenter__()
        assert error.value.code == 11 and not isolated_target.exists()
        assert error.value.__context__ is error.value.__cause__ is None
        assert "private-demo" not in repr(error.value)

    asyncio.run(exercise())


def test_body_cancellation_survives_resource_close_error(monkeypatch):
    async def failing_close(context):
        raise api.BusinessError(11)

    async def exercise():
        entered = asyncio.Event()

        async def owner():
            async with api.KmdrEngine():
                entered.set()
                await asyncio.Future()

        with monkeypatch.context() as change:
            change.setattr(_engine.EngineContext, "aclose", failing_close)
            worker = asyncio.create_task(owner())
            await entered.wait()
            worker.cancel()
            with pytest.raises(asyncio.CancelledError):
                await worker
        async with api.KmdrEngine():
            pass

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))


def test_repeated_exit_with_cancellation_keeps_exclusive_until_finished(monkeypatch):
    close = _engine.EngineContext.aclose

    async def exercise():
        closing, release = asyncio.Event(), asyncio.Event()
        closed = []

        async def pause(context):
            closing.set()
            await release.wait()
            await close(context)
            closed.append(context)

        monkeypatch.setattr(_engine.EngineContext, "aclose", pause)
        scope = await api.KmdrEngine().__aenter__()
        scope.get(Example)
        first = asyncio.create_task(scope.__aexit__(None, None, None))
        await closing.wait()
        again = asyncio.create_task(scope.__aexit__(None, None, None))
        try:
            with pytest.raises(api.BusinessError):
                scope.get(Example)
            for _ in range(2):
                first.cancel()
                with pytest.raises(api.ConfigInUseError):
                    await api.KmdrEngine().__aenter__()
                assert not first.done() and not again.done() and not closed
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        await again
        await scope.__aexit__(None, None, None)
        assert len(closed) == 1
        async with api.KmdrEngine():
            pass

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))


def test_cancellation_during_thread_acquisition_waits_for_release(monkeypatch):
    acquire = _exclusive.acquire

    async def exercise():
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()

        def pause():
            result = acquire()
            loop.call_soon_threadsafe(entered.set)
            release.wait(timeout=5)
            return result

        monkeypatch.setattr(_exclusive, "acquire", pause)
        scope = api.KmdrEngine()
        owner = asyncio.create_task(scope.__aenter__())
        try:
            await entered.wait()
            monkeypatch.setattr(_exclusive, "acquire", acquire)
            owner.cancel()
            with pytest.raises(api.ConfigInUseError):
                await api.KmdrEngine().__aenter__()
            assert not owner.done()
            owner.cancel()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await owner
        async with api.KmdrEngine() as restarted:
            assert isinstance(restarted.get(Example), Example)

    asyncio.run(asyncio.wait_for(exercise(), timeout=10))
