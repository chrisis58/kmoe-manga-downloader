# 书籍资料和卷列表

从 `kmdr.kmoe.models` 导入 `BookInfo`、`VolInfo`、`VolumeType` 即可独立使用，不需要初始化 Engine、终端或 MCP。旧路径 `kmdr.core` 和 `kmdr.core.structure` 仍返回同一组类型。

```python
from kmdr.kmoe.models import BookInfo

book = BookInfo("b1", "示例书", "/c/b1.htm", "甲、乙", "連載", "", ("HD",))
assert book.region == book.language == book.description == ""
```

`BookInfo` 不可变，原位置参数依次为 `id, name, url, author, status, last_update, tags`；`tags` 可省略，保存为元组。其后依次追加 `region`（地区）、`language`（语言）和 `description`（纯文本简介），均可按关键字传入，未知时为 `""`。卷类型和卷字段不变。

使用借用会话的 `KmoeClient` 时，`await client.book_details(book.url, known_book=book)` 返回含 `book` 和 `volumes` 的详情，不修改传入的 `book`。也可以只传书链。搜索不会为补资料逐本访问详情。原书链是站点数据，不代表已获授权向其来源发送凭证。

详情优先保留已知的非空作者、状态、更新时间、地区、语言和简介。缺项仅从本次页面补全，不为此额外请求站点。多位可见作者按页面顺序用 `、` 连接，不包含维护者和扫图者。没有可靠更新时间时留空，不能用出版年份推断。书名、书籍 ID 和可见标签仍按详情页取得；可选资料缺失不影响列卷，缺少有效书名、书籍 ID 或卷查询标识仍会报错。

简介优先读取页面的可见正文，缺失时只识别明确写向简介容器的单个静态字符串。保留可读换行和链接文字，去掉标签、链接目标、脚本和样式。不执行页面代码，不请求图片或外部脚本。仅有登录提示、动态表达式或歧义赋值时不推测内容。前端应继续把这些站点文字当作不可信文本，不当作 HTML 或命令执行。
