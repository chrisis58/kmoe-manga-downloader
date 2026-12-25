from argparse import Namespace
from unittest.mock import Mock, call

import pytest

from kmdr import engine as api
from kmdr.frontend.terminal.arguments import argument_parser
from kmdr.frontend.terminal.picker import PICKERS, ArgsFilterPicker, DefaultVolPicker
from kmdr.frontend.terminal.registry import ComponentRegistry, Registry
from kmdr.frontend.terminal.routes import AUTHENTICATOR, CONFIGURER


def test_predicate_order_attribute_and_value_matching():
    registry = Registry("测试")

    @registry.register(order=5)
    class Fallback:
        pass

    @registry.register(predicate=lambda args: False, order=-2)
    class Never:
        pass

    @registry.register(predicate=lambda args: args.decision, hasvalues={"choice": 2}, hasattrs={"x"}, containattrs={"alt"})
    class Choice:
        def __init__(self, other):
            pytest.fail("不能按构造参数推断条件或在解析时构造")

    @registry.register(hasattrs={"x", "y"})
    class Specific:
        pass

    assert registry.resolve(Namespace(decision=True)) is Choice
    assert registry.resolve(Namespace(decision=False, choice=2, x=1)) is Fallback
    assert registry.resolve(Namespace(decision=None, choice=2, x=0)) is Choice
    assert registry.resolve(Namespace(decision=None, choice=2, x=None)) is Fallback
    assert registry.resolve(Namespace(decision=None, choice=2, alt=None)) is Choice
    assert registry.resolve(Namespace(decision=None, choice=1, alt=True)) is Fallback
    assert registry.resolve(Namespace(decision=True, choice=2, x=0, y=False)) is Specific


def test_no_match_or_failed_construction_never_tries_another_component():
    registry = ComponentRegistry("配置")
    engine = Mock()
    args = Namespace(password="fixture-secret")
    registry.register(hasattrs={"key"})(api.DefaultConfigurer)
    with pytest.raises(api.BusinessError) as failure:
        registry.get(args, engine)
    assert failure.value.code == 12 and "fixture-secret" not in repr(failure.value.info)
    engine.get.assert_not_called()
    registry.register(order=1)(api.DefaultAccountManager)
    error = api.BusinessError(11)
    engine.get.side_effect = error
    args.key = "test"
    with pytest.raises(api.BusinessError) as failed:
        registry.get(args, engine)
    assert failed.value is error
    engine.get.assert_called_once_with(api.DefaultConfigurer)


def test_current_engine_and_local_construction():
    one, two = Mock(), Mock()
    args = Namespace()
    assert CONFIGURER.resolve(args) is api.DefaultConfigurer
    assert CONFIGURER.get(args, one) is one.get.return_value
    assert CONFIGURER.get(args, two) is two.get.return_value
    assert CONFIGURER.get(args, one) is one.get.return_value
    assert one.get.call_args_list == [call(api.DefaultConfigurer)] * 2
    two.get.assert_called_once_with(api.DefaultConfigurer)
    assert isinstance(PICKERS.get(args), DefaultVolPicker)
    args.volume = "all"
    assert isinstance(PICKERS.get(args), ArgsFilterPicker)
    assert PICKERS.get(args) is not PICKERS.get(args)


@pytest.mark.parametrize("command", ["login", "status", "search", "download"])
def test_fast_auth_only_for_search_and_download(command):
    assert AUTHENTICATOR.resolve(Namespace(command=command, fast_auth=False)) is api.DefaultAuthenticator
    expected = api.CachedAuthenticator if command in ("search", "download") else api.DefaultAuthenticator
    assert AUTHENTICATOR.resolve(Namespace(command=command, fast_auth=True)) is expected


@pytest.mark.parametrize(
    ("options", "name"),
    [
        ([], "ReferViaDownloader"),
        (["-m", "2"], "DirectDownloader"),
        (["-P"], "FailoverReferViaDownloader"),
        (["-m", "2", "-P"], "FailoverDirectDownloader"),
    ],
)
def test_choose_one_download_strategy(options, name):
    from kmdr.frontend.terminal.strategies import DOWNLOADER

    engine = Mock()
    args = argument_parser().parse_args(["download", *options])
    expected = getattr(api, name)
    assert DOWNLOADER.resolve(args) is expected
    engine.get.assert_not_called()
    assert DOWNLOADER.get(args, engine) is engine.get.return_value
    engine.get.assert_called_once_with(expected)
