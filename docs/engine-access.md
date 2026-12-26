# 受限引擎与本机凭证

`KmdrEngine()` 默认保留普通 CLI 和进程内调用的行为。需要隔离外部工具时，由受信任的启动者创建 `AccessPolicy`，不要让客户端构造策略或选择组件。策略只约束引擎内置的站点与文件访问，不是任意 Python 扩展的进程沙箱。

```python
import os
from kmdr.engine import AccessPolicy, KmdrEngine, RestrictedAccess

async def inspect_link(link: str):
    policy = AccessPolicy(start_dir=os.getcwd(), file_origins=("https://cdn.example",))
    async with KmdrEngine(access_policy=policy) as engine:
        access = engine.get(RestrictedAccess)
        startup = await access.initialize()
        # startup.path 只供本机展示，不能转发给远程客户端。
        return await access.validate_book_url(link)
```

初始化前不允许访问站点或下载目标。首次初始化按 `dest`、已保存的下载目录、启动目录的顺序固定根目录，返回的 `source` 分别是 `explicit`、`config`、`cwd`。相对目录按启动位置解释，无效值不回退。重复初始化只返回已固定的结果。修改范围需要关闭引擎并重新创建。

书链校验不发请求，对合法来源保留原始链接，输入无效报 41。文件来源只能额外指定精确 HTTPS 来源；它不授予选站和转发凭证的权利。[MCP 的默认 CDN](mcp.md) 由服务入口加入，独立创建的 `AccessPolicy` 不会自动加入。下载期间请保持目录由本机用户控制。

## 本机服务令牌

`engine.get(ServiceCredentials)` 是独立的本机组件，不扩展 `Configurer` 的抽象方法。`await read()` 在未启用时返回 `None`；`await initialize(candidate)` 返回当前 `ServiceToken` 和本次是否创建；`await replace(candidate)` 显式重置。候选值应由本机入口用 `ServiceToken(secrets.token_urlsafe(32))` 生成。只有本机配对或请求鉴权需要访问 `.value`，不要将该对象交给通用序列化器。

令牌不是加密存储。POSIX 配置和父目录权限分别不超过 `0600` 和 `0700`。Windows 区分文件与父目录，额外具名只读访问只在本机警告，公共读取文件或可篡改配置等危险授权仍拒绝。程序不替用户更改权限。保存与账号更新共用写锁；写入失败不发布新令牌，取消时等待实际写入结束。若取消发生在替换期间，停服后用 `kmdr mcp token show` 核对实际保存的值。
