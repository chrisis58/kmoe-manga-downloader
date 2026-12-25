"""实现选择只依赖本次命令的有效参数，与组件的构造参数无关。"""

from kmdr import engine as api

from .registry import ComponentRegistry

CONFIGURER = ComponentRegistry[api.Configurer]("配置组件")
CONFIGURER.register()(api.DefaultConfigurer)

ACCOUNT_MANAGER = ComponentRegistry[api.AccountManager]("账号管理组件")
ACCOUNT_MANAGER.register()(api.DefaultAccountManager)

AUTHENTICATOR = ComponentRegistry[api.Authenticator]("认证方式")
AUTHENTICATOR.register(predicate=lambda args: args.command in ("search", "download") and args.fast_auth, order=-1)(api.CachedAuthenticator)
AUTHENTICATOR.register()(api.DefaultAuthenticator)

CATALOGERS = ComponentRegistry[api.Cataloger]("目录查询方式")
CATALOGERS.register(hasvalues={"command": "search"}, hasattrs={"keyword"})(api.DefaultCataloger)
CATALOGERS.register(hasvalues={"command": "download"})(api.DefaultCataloger)

LISTERS = ComponentRegistry[api.Lister]("详情查询方式")
LISTERS.register(hasvalues={"command": "download"})(api.DefaultLister)
