# MCP 查询示例

先在服务机器登录，再按[监听与访问控制](mcp-http.md)连接。以下是四次独立的 `tools/call` 参数，使用虚构书名和书链；每次都需发送认证头。客户端也可以将 `name`、`arguments` 分别传给 SDK 的 `call_tool`。实际输入和输出约束以 `tools/list` 返回的 Schema 为准。

读取 `structuredContent` 中的 `data`、`warnings` 和 `error`。正常结果 `error` 为 `null`；工具错误 `isError` 为真、`data` 为 `null`。业务码 21 表示站点登录缺失或失效，应停服、在服务机器执行 `kmdr login -u USERNAME`（替换用户名）并重启服务。它不同于 HTTP 401，后者需要检查服务令牌。

## 搜索书籍：`search_books`

```json
{"name":"search_books","arguments":{"keyword":"星港","page":1}}
```

`keyword` 必须非空，不能用空关键词查看关注列表。`page` 从 1 开始，默认 1。结果含当前页 `page`、总页数 `total_pages`、本页数量 `count` 和 `books`。搜索不会逐本查询详情。未命中时 `books` 为空；页面损坏或含不受信任的书链则整页报 53，不能把失败当作零结果。

从书目中选定一本，取它的 `url` 原样用于下一步。例如搜索得到 `/c/aZ90.htm`，不要用 `id` 拼链接。

## 查看书籍概况：`get_book_details`

```json
{"name":"get_book_details","arguments":{"book_url":"/c/aZ90.htm"}}
```

仅需可信书链，无需先搜索。`book` 含书名、作者、状态、更新时间、标签及能取得的地区、语言和纯文本简介，缺失的可选文本可能为空。`volume_summary` 列出全书卷数 `total`、标称大小 `total_size_mb` 和单行本 `volume`、番外 `extra`、连载 `serialized` 的数量及原序首尾卷名。没有该类卷时首尾均为 `null`。这里没有卷列表，标称大小也不是扣除本地已有文件后的待下载量。

## 浏览或检索书内卷：`search_volumes`

```json
{"name":"search_volumes","arguments":{"book_url":"/c/aZ90.htm","keyword":"特别篇","type":"extra","page":1,"page_size":20}}
```

只传 `book_url` 即可浏览。可按卷名子串 `keyword`、类型 `type`（默认 `all`，另有 `volume`、`extra`、`serialized`）和站点索引数组 `indices` 同时过滤。索引不是页内行号，连载只匹配起始话数。`page` 从 1 开始，`page_size` 默认 20、可选 1 至 100。每次重新查询，结果 `total` 为分页前命中数，`volumes` 只含当前页，保留站点顺序。

同名卷仍是不同条目。先核对卷资料，再将目标的 `id` 原样用于下载选择，保留前导零；不要凭卷名或起始话数推断收录范围。详情和卷检索都不会检查本地文件或创建下载任务。

## 查看当前账号配额：`get_quota`

```json
{"name":"get_quota","arguments":{}}
```

工具在线验证当前登录账号，不接收用户名或 `use_pool`。结果只含账号状态 `status`、额度是否已知 `quota_known`、可用量 `available_mb` 和普通、VIP 分项 `user_quota`、`vip_quota`。每个存在的分项包括余额、总量、已用量（单位 MB）以及月重置日。`available_mb: 0` 是已知零余额，`quota_known: false` 且 `available_mb: null` 表示无法确定；结果不是整个凭证池的余额。
