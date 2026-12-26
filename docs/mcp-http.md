# MCP 的监听与访问控制

## 只在本机使用

安装 [MCP 可选依赖](../README.md) 后，在服务机器上执行 `kmdr login -u USERNAME`（将 `USERNAME` 换成用户名，按提示隐藏输入密码），再启动前台服务：

```sh
kmdr mcp serve --host 127.0.0.1 --port 8000
```

将客户端的 Streamable HTTP 地址设为 `http://127.0.0.1:8000/mcp`。这也是省略监听参数时的默认地址。客户端须从自己的安全凭据存储中为**每个请求**发送下列头，包括初始化、工具发现、调用和重连：

```http
Authorization: Bearer <本机取得的令牌>
```

首次保存成功时，服务只在本机交互终端显示一次令牌。正常重启会复用令牌。需要再次查看或怀疑泄露时，先停服，再用 `kmdr mcp token show` 查看，或用 `kmdr mcp token reset` 重置并更新客户端。重置成功后，旧令牌失效。不要把令牌放进 URL、命令行、源码或日志。持令牌者共享登录、整个凭证池的额度和取消权限；这不是 OAuth 或多租户服务。

## 服务怎样判断请求

| 顺序 | 检查 | 不通过时 |
| --- | --- | --- |
| 1 | 恰好一个 `Host`，主机与端口在允许集合内 | 421 |
| 2 | 原生客户端可省略 `Origin`；存在时必须唯一，协议、主机和有效端口匹配 | 403 |
| 3 | 恰好一个正确的 `Authorization: Bearer …`，无查询串 | 401，并返回 `WWW-Authenticate: Bearer` 挑战 |

拒绝发生在读取工具参数之前。代理或 HTTP 解析器也可能更早拒绝畸形请求。`Forwarded`、`X-Forwarded-Host`、`X-Forwarded-Proto` 等不能代替上述头。允许某个来源不等于开放浏览器跨域访问，也不免除令牌校验。

- 默认只允许监听主机、端口与对应的 HTTP 来源。`localhost` 与 `127.0.0.1` 不是同一个主机。`--host 0.0.0.0` 或 `--host ::` 会扩大网络监听范围，但默认分别只接受 `127.0.0.1` 或 `[::1]` 及对应端口，不会允许任意 `Host`。
- `--allow-host` 和 `--allow-origin` 可以分别重复添加精确值。前者写 `主机:端口`，省略端口按本服务的明文 HTTP 默认端口 80 处理；后者写 `http://主机:端口` 或 `https://主机:端口`，省略端口分别按 80 或 443 处理。IPv6 在这两种参数中均用方括号包围。不能包含用户信息、路径、末尾斜杠、查询、片段或通配符。
- 两个名单彼此独立，不会因允许一个 `Host` 就自动允许其浏览器来源。它们也不授权引擎访问额外的文件来源。

## 经可信 HTTPS 反向代理访问

不要将明文监听直接暴露到公网。以下示例假定 Nginx 与服务在同一机器上，只允许受信任的网络从 `https://mcp.example.org/mcp` 接入；域名、证书路径和示例网段须替换为自己的设置。

```sh
kmdr mcp serve --host 127.0.0.1 --port 8000 --allow-host mcp.example.org:443 --allow-origin https://mcp.example.org
```

```nginx
server {
    listen 443 ssl;
    server_name mcp.example.org;
    ssl_certificate     /etc/nginx/tls/fullchain.pem;
    ssl_certificate_key /etc/nginx/tls/privkey.pem;
    access_log off;

    location = /mcp {
        allow 192.0.2.0/24;
        deny all;
        if ($http_host !~* "^mcp[.]example[.]org(:443)?$") { return 421; }

        proxy_http_version 1.1;
        proxy_set_header Host mcp.example.org:443;
        proxy_set_header Connection "";
        proxy_buffering off;
        proxy_pass http://127.0.0.1:8000;
    }
    location / { return 404; }
}
```

代理先核对客户端的真实 `Host`，再将它规范为带明确端口的上游 `Host`。保留原始 `Authorization` 和 `Origin`，不要代填令牌、伪造或删除来源。确保整个代理链不会将重复头悄悄合并为一个有效值，也不要在代理、追踪或错误日志中记录请求头、查询串或正文。部署前用无令牌请求确认返回 401，再用可信客户端验证工具发现。
