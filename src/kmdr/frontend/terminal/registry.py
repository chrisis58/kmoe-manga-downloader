"""参数匹配与构造分开：注册表不持有引擎或业务实例。"""

from argparse import Namespace
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Generic, Optional, TypeVar

from kmdr.engine import BusinessError, Component, KmdrEngine

T = TypeVar("T")
C = TypeVar("C", bound=Component)
Predicate = Callable[[Namespace], Optional[bool]]


@dataclass(frozen=True)
class _Rule(Generic[T]):
    cls: type[T]
    hasattrs: frozenset[str]
    containattrs: frozenset[str]
    hasvalues: tuple[tuple[str, object], ...]
    predicate: Optional[Predicate]
    order: int

    def matches(self, args: Namespace) -> bool:
        decision = self.predicate(args) if self.predicate else None
        if decision is not None:
            return decision
        return all(hasattr(args, key) and getattr(args, key) == value for key, value in self.hasvalues) and (
            all(getattr(args, key, None) is not None for key in self.hasattrs) or any(hasattr(args, key) for key in self.containattrs)
        )


class Registry(Generic[T]):
    def __init__(self, name: str):
        self._name = name
        self._rules: list[_Rule[T]] = []

    def register(
        self,
        *,
        hasattrs: Iterable[str] = (),
        containattrs: Iterable[str] = (),
        hasvalues: Optional[Mapping[str, object]] = None,
        predicate: Optional[Predicate] = None,
        order: int = 0,
    ) -> Callable[[type[T]], type[T]]:
        """显式声明条件。同优先级先匹配必需属性较多的规则，再按注册顺序。"""

        def add(cls: type[T]) -> type[T]:
            rule = _Rule(cls, frozenset(hasattrs), frozenset(containattrs), tuple((hasvalues or {}).items()), predicate, order)
            if rule in self._rules:
                raise ValueError(f"{self._name} 已注册该规则")
            self._rules.append(rule)
            self._rules.sort(key=lambda item: (item.order, -len(item.hasattrs)))
            return cls

        return add

    def resolve(self, args: Namespace) -> type[T]:
        for rule in self._rules:
            if rule.matches(args):
                return rule.cls
        error = BusinessError(12)
        error.hint = f"没有匹配的{self._name}，请检查命令参数"
        raise error


class ComponentRegistry(Registry[C]):
    def get(self, args: Namespace, engine: KmdrEngine) -> C:
        return engine.get(self.resolve(args))


class LocalRegistry(Registry[T]):
    def get(self, args: Namespace) -> T:
        return self.resolve(args)()
