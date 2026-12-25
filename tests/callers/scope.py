"""仅实现异步作用域和同步 get 的替身，未提供的组件一律不可用。"""


def public_scope(components, calls):
    active = False

    class Scope:
        __slots__ = ()

        async def __aenter__(self):
            nonlocal active
            assert not active
            active = True
            return self

        async def __aexit__(self, *exc):
            nonlocal active
            active = False

        def get(self, cls):
            assert active
            calls.append(cls)
            return components[cls]

    return Scope()
