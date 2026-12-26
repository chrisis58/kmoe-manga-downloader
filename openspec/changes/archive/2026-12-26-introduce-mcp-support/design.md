# Design

## Context

[提案](proposal.md)基于 `99c1f75`。第一阶段已有六类业务契约，[独立调用示例](../../../examples/engine_preview.py)和[无终端集成测试](../../../tests/integration/check_headless.py)展示了同一作用域内预览、多批、观察、取消和重启。当前入口只延迟导入终端；配置和下载执行都在 Engine 内。以下是新增设计，不代表第二阶段已实现。

| 现有事实 | 接入决策 |
| --- | --- |
| 下载器公开 `plan`、`submit`、同步查询和异步取消；调度在引擎内共享 | 不使用假设的 `engine.planner`、`engine.downloads` 或前端持有的任务表 |
| 目录条目的 ID 取自链接，详情 ID 取自页面，卷列表另用 Book Hash | 只以书链定位，执行用本次详情，不假定两个 ID 相同 |
| 仅凭链接读取详情时，现有解析没有从页面补全作者和状态；卷列表已按站点顺序取得 | 在协议层补齐基本资料，在 MCP 层分别提供整书概况和分页卷检索，不新增站点接口 |
| 配置视图只给出回调是否已设置；`callback=None` 会继承本地 shell 模板 | 预览与提交均传空字符串，使用已有能力，不扩展回调协议 |
| 选站可匿名探测陌生来源；文件请求跨域会去掉 Cookie，但仍可能访问新地址 | 发送凭证的授权不能替代允许发出请求的授权 |
| 路径规范化用于查重；传输仍按路径打开文件、合并和重命名 | 只在前端检查一次目标或只比较字符串前缀不足以防止越界 |

## Goals / Non-Goals

**Goals:**

- 让普通前端和 Agent 使用相同的可发现输入、可判定结果和恢复提示。协议请求结束不决定下载生命周期。
- 只通过 `kmdr.engine` 公开入口和不可变业务数据编排。新增策略可选，既有调用方不新增必填参数，SDK 不进入 Engine 或协议库。

**Non-Goals:**

- 不把引擎批次映射为 MCP Tasks、长请求或通知订阅。不按连接分配账号、文件目录或访问权，不实现 OAuth、远程管理、跨进程只读旁路或多副本服务。
- 不复制调度、配额或下载选卷算法，不新增文件完整性校验、安全回调或书库索引。详情回答“这本书有什么”，卷检索回答“要找的是哪些卷”，计划和任务记录分别回答“哪些文件待下载”“执行到了哪里”。

## Decisions

### 1. 统一入口，隔离可选依赖

保留唯一脚本 `kmdr`。在 `main:entry_point` 做轻量子命令分流，`mcp` 作为顶层子命令进入 `frontend/mcp`；不扫描任意位置的字符串，`kmdr search mcp` 仍是搜索。顶层帮助列出新入口，`kmdr mcp --help`、子命令帮助和版本不读配置。终端参数、Registry、Rich 和 MCP 参数解析相互独立；不将 `--mode`、`--fast-auth` 等终端参数隐式传给服务。

| 操作 | 依赖与行为 |
| --- | --- |
| `kmdr mcp serve` | 先检查 Python `>=3.11,<3.15` 和可选依赖，再创建服务。缺条件时中文提示 `pip install "kmoe-manga-downloader[mcp]"`，不进入引擎 |
| `kmdr mcp token show` | 只在本机交互终端显式显示，重定向或无令牌时非零退出且不输出秘密，不因查看创建令牌 |
| `kmdr mcp token reset` | 停服后替换并提示重新配置客户端，不在普通输出显示新值。两条管理命令只依赖基础包，均走 Engine 独占 |

Poetry 声明 `mcp` extra，选官方 `mcp>=2.4.1,<3`，仅在上述解释器范围解析；直接使用的 ASGI 运行器和模型库也作为同条件可选直接依赖声明并锁定。不选单独的 FastMCP 包或 SDK 的 CLI extra。保持默认包 `>=3.9,<3.15` 和导入路径的 3.9 语法兼容；低版本安装器可能跳过带标记的依赖，不能仅凭 extra 安装成功判断可启动。

依据：[2.4.1 发布元数据](https://pypi.org/project/mcp/2.4.1/)、[版本化 SDK 说明](https://github.com/modelcontextprotocol/python-sdk/tree/v2.4.1)、[运行服务](https://py.sdk.modelcontextprotocol.io/run/)。这是选型依据，锁解析、实际安装与兼容性由任务 1、10 验证。

### 2. 服务生命周期与请求取消

使用 `MCPServer(log_level=None)` 避免 [SDK 默认日志处理器](https://github.com/modelcontextprotocol/python-sdk/blob/v2.4.1/src/mcp/server/mcpserver/utilities/logging.py)尝试导入 Rich。用其 `streamable_http_app(stateless_http=True)` 提供 `/mcp`，最外层 ASGI 包装只处理 HTTP 访问控制，透传 lifespan。单进程单事件循环，禁用 reload 和多 worker。目标为 [2026-07-28 Streamable HTTP](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http)，同时验证 [2025-11-25 客户端](https://py.sdk.modelcontextprotocol.io/run/legacy-clients/)的 initialize 路径；版本发现、协商和报文交由 SDK，不实现另一套协议。无状态指传输，不是每次调用新建 Engine。

1. 解析并校验启动参数，在 [服务 lifespan](https://py.sdk.modelcontextprotocol.io/handlers/lifespan/) 中只进入一次 `async with KmdrEngine(...) as engine`。在就绪前确定受限范围、读取安全配置视图、校验生效设置、加载或初始化令牌。不预登录、不为查询启动下载消费者。任何步骤失败都不对外就绪；绑定失败同样走退出路径。
2. 工具取得同一服务上下文，只为本次调用创建请求和认证提供者，不将身份、选择或异常存到组件。鉴权层在上下文未就绪时拒绝请求。若改为挂载子应用，必须由最外层 lifespan 唯一进入 `session_manager.run()`，不能再进入第二个 Engine。
3. 以 Engine 原子接收为分界。按协议取消尚在处理的请求并等待本次资源回收；未接收时不留下半批，已接收后即使响应丢失也不调用 `cancel_batch`。批次不能挂在 HTTP 请求的取消作用域内。仅活动重复能找回原任务，不能承诺跨终态或重启幂等。
4. 停服先关闭请求入口并收回在途工具，再退出引擎；沿用其停止排队及运行工作、等待文件写入与保存、释放会话和独占的顺序。不把超时、断连或进程消失解释为下载成功。不引入提前放锁的强退计时器。

### 3. 单文件令牌与入站验证

在现有 `~/.kmdr` 按需新增 `mcp.access_token`，只保存一份服务秘密，不在通用下载选项中注册。选择可取回的随机令牌而非仅存摘要，是为了停服后可为新前端执行 `token show`。与站点 Cookie 同属敏感数据，**不等于加密存储**。普通 CLI 未启用服务时不创建该节点。

现有文件与替换用的临时文件均检查，拒绝危险链接，不改系统权限。POSIX 仍要求当前用户私有。Windows 按个人电脑场景检查：不要求主目录归当前用户，允许目录列举；拒绝公共主体可改写目录、配置文件内容公开可读或非信任主体可写配置等情形。文件允许当前用户、SYSTEM 或内置管理员组所有。额外具名只读授权可能使其他用户看到秘密，按配置作用域仅在本机警告一次，不阻止服务，不将授权主体、路径或秘密写进警告。

- 最小契约：新增由 `engine.get(...)` 取得的专用配置组件，提供查询、缺失时初始化、显式替换；不向现有 `Configurer` 增加必实现的抽象方法。令牌由本机 MCP 入口用 `secrets.token_urlsafe(32)` 生成；专用值对象隐藏 `repr`，标注 `sensitive`，不进入 `ConfigView`、异常、SDK 通用序列化或工具上下文。读取时区分从未配置和字段损坏，只允许显式重置修复后者。
- 在现有配置写锁内基于最新状态生成完整候选，沿用目标复核和同目录原子替换。仅写成功后合并服务字段，保留期间发生的其他更新及其待保存标记；失败不把候选留在脏状态供关闭时重试。取消等实际写入结束并按落盘事实处理。首次保存后仅向本机交互终端展示一次；无终端提示以后停服查看。重启复用，全部重置移除，局部清理保留。令牌管理与 `config -l` 均无独占例外（14）。
- 默认 `127.0.0.1:8000/mcp`。`--host`、`--port` 选择监听，`--allow-host`、`--allow-origin` 可重复指定精确值，默认只允许本机对应主机及同源地址。监听通配地址不代表允许任意 Host。校验实际主机和端口、存在的 Origin（协议、主机、有效端口），无 Origin 的原生客户端仍必须鉴权。拒绝重复、歧义或非法头；非法 Host 返回 421，非法 Origin 返回 403。不要盲信转发头或开放通配跨域。
- 所有到达 MCP 端点的协议请求在解码业务前验证唯一 `Authorization: Bearer <token>`，用 `secrets.compare_digest` 比对；缺失、错误或旧令牌返回 401，含 Bearer 挑战。禁止查询串令牌、无令牌开关、客户端指定身份、环境变量绕过和远程获取令牌。不把固定头验证宣传为 OAuth 发现。远程部署由可信反代终止 HTTPS，限制可达网络、Host 和来源，保留认证头且关闭敏感访问日志；不直接将明文监听暴露到公网。

### 4. 可选 Engine 访问策略

给 `KmdrEngine` 增加一个可选、不可变的受限访问策略，默认不启用。服务入口创建时注入策略及启动目录、可选目录覆盖和文件来源集合；通过新公开的受限配置操作在就绪前固定生效目录并返回安全的本机启动摘要，不允许工具更改。未完成初始化时受限操作一律拒绝，不回落为无限制模式。下述规则在 Engine 内执行，不暴露上下文、网关、真实代理或凭证快照给前端。

**站点和文件来源分开。** 重用书链解析与 `select_site` 的来源规范化，在受限模式下提供公开书链校验操作，用于工具输入和搜索输出。只接受现有桌面、移动与相对书页语法，保留合法 `?from=search`、`#volumes` 和大小写。协议相对链接按已有规则解析后再校验。拒绝用户信息、额外查询参数、裸 ID 和直链。绝对来源必须精确匹配内置或当前明确确认的镜像；不可信输入报 41，不剥离主机，不做匿名探测。上游返回不可信书链报 53，不回显。相对链接跳过未确认的历史偏好；可信链接保持原选站顺序。不能用脱敏配置里的 `base_url` 推断授权。

在选站候选构造及实际出站边界双重校验，包括匿名探测、账号刷新和取源，不只检查带凭据的请求。保留协议层不自动跟随站点跳转的行为。除可信站点外，MCP 入口把已验证的 `https://dlkm.kmoe8.com` 加入仅供匿名下载的文件来源，不改变独立 Engine 的默认值。启动者可通过可重复的 `--allow-file-origin` 追加精确 HTTPS 来源，不接受通配符、用户信息或路径，不扩展站点或凭证授权。对取源结果及每次 `Location` 解析成实际目标后、发送前检查，包括范围探测、重试、回退及换号；跨来源不恢复 Cookie，MCP 令牌从不转交。未授权来源报 51 和 `FILE_ORIGIN_DENIED`，提示本机核实后显式授权，不回显来源、不重放取源、不撤销已确认用量。代理只由 Engine 解析本机配置，部署者须信任该代理与本机解析环境。

**文件访问。** `--dest` 优先于已存 `dest`，均未给出才使用启动工作目录并提示；相对目录按启动目录固定。启动时验证根为可访问、可写目录，固定规范位置与目录身份，输出实际目录及来源；显式无效值不得退回工作目录。保持文件命名算法不变。对规划 `_targets`、接收 `_inspect`、执行前已有文件判断及传输 I/O 使用同一根约束；在任何存在性判断前验证，不能先读根外再报错。

拒绝目录穿越、链接、重解析点、危险路径别名和不可信多重硬链接；不能只靠 `realpath` 后按原字符串重新打开。逐级以受信任目录句柄访问，POSIX 采用相对目录描述符和拒绝跟随链接的打开、检查与发布，Windows 使用等效的受控句柄和重解析点检查，不能保证时拒绝相应操作。覆盖建目录、断点读取与截断、单流临时文件、各分片、合并、重命名和清理。规划或接收前越界报 41（位置不允许），与不同内容路径冲突 48 区分；接收后阻止越界 I/O，按卷报告 51，已完成发布后的清理问题只告警。首版要求下载目录由本机用户控制，不承诺抵御拥有同等系统权限的恶意进程。

**回调。** 由 `DefaultConfigurer.read()` 的 `callback_configured` 决定是否附加 `CALLBACK_DISABLED`，与其他警告去重；两条路径无条件传 `DownloadOptions(callback="")`。不读取、拆分、转换或执行本地命令，避免 `None` 触发继承。

### 5. 八个工具的输入输出

以 SDK 发布的输入及输出 JSON Schema 为准。字段名使用下表，未注明可选的输入必填。严格类型、嵌套对象拒绝额外字段，拒绝布尔冒充数值、非有限数和缺失输入；不让 SDK 的校验错误回显原值。以下字段与命令拼写是本提案的接口设计，示例使用虚构数据。

| 工具 | 输入 | 成功数据 `data` |
| --- | --- | --- |
| `search_books` | 非空 `keyword`，可选正整数 `page=1` | `books`、`page`、`total_pages`、`count`；书目含 `id,url,name,author,status,last_update,tags` |
| `get_book_details` | 仅 `book_url` | `book,volume_summary`；不附卷列表、本地状态或 Book Hash |
| `search_volumes` | `book_url`；可选 `keyword,type,indices,page=1,page_size=20` | `total,page,page_size,volumes`；每卷含 `id,name,type,index,size_mb,pages,is_last` |
| `get_quota` | 空对象 | `status,quota_known,available_mb,user_quota,vip_quota`；分项只含余额、总量、用量和重置日，未知用 `null`，不含用户名、备注或池成员 |
| `plan_download` | 共同下载输入 | `book,selected,pending,skipped,target_dir,format,method,use_pool,estimate_mb,check,summary`；`check` 包含 `required_mb,available_mb,quota_known,insufficient` |
| `submit_download` | 同一输入，不接受预览对象或计划句柄 | `batch_id,state,summary,skipped,tasks,target_dir`；空选标识和状态为 `null`，列表为空；非空直接投影接收快照 |
| `get_progress` | 非空 `batch_id` 或 `task_id` 二选一 | 批次返回 `batch_id,state,summary,skipped,tasks,result`；单卷返回任务快照，终态含结果 |
| `cancel_batch` | 仅 `batch_id` | 当前批次快照，`stopping` 不等于 `cancelled`，已终止时原样返回终态；不从卷任务 ID 截取批次 ID |

#### 5.1 详情资料与卷概况

在 `kmdr.kmoe` 的 `parse_book` 中补全资料，不让 MCP 解析 HTML。匿名抽查的公开书页（如 [10204](https://kxx.moe/c/10204.htm)、[0202ff](https://kxx.moe/c/0202ff.htm)）在 `td.author` 下提供带标签的作者、状态、地区和语言；更新栏可能为空。简介容器可能只有访问提示，正文可出现在内联赋值中。样本只用于确认页面结构，离线测试手写虚构样本，不依赖页面持续可用。

- 在不可变 `BookInfo` 的 `tags` 后追加 `region,language,description` 三个字符串，默认 `""`，沿用 `author,status,last_update`。保留原位置参数、兼容导入及 Engine 共享模型，补齐公开视图标量检查。不改书卷 ID、原链接、命名、去重和下载选卷规则；不要求普通 CLI 输出新增资料。
- 在作者字段的局部范围提取可见作者，跳过空值与隐藏项，多个名字按原序以 `、` 连接；状态、地区和语言按标签边界识别，不按整页链接或固定列号猜测。保留已有非空有效资料，仅补空缺；没有可靠更新时间就保留已知值或留空，不用出版年份代替。继续按原规则取得详情 ID、标题和可见标签。
- 简介优先读取 `#div_desc_content` 中非占位正文。只有在缺失时才识别针对该容器的明确静态字符串赋值（如 `document.getElementById("div_desc_content").innerHTML = "…";`）。复用受限词法解析，排除注释、伪装在字符串内的赋值、表达式及歧义结果。不执行脚本或请求资源。解析为纯文本，去掉脚本、样式、标签、链接目标和控制字符，保留可读换行。无法可靠提取时该字段留空或沿用已知值，不削弱必需字段校验。
- 仅详情的 `book` 在书目字段上附这三个新字段；搜索书籍和下载计划保留精简书目投影，不逐本请求详情。详情不提供返回目录的开关，响应中没有 `volumes` 键。浏览目录或获取卷 ID 使用 `search_volumes`。

`volume_summary` 示例：

```json
{
  "total": 3,
  "total_size_mb": 185.5,
  "volume": {"count": 2, "first": "第01卷", "last": "第02卷"},
  "extra": {"count": 1, "first": "特別篇", "last": "特別篇"},
  "serialized": {"count": 0, "first": null, "last": null}
}
```

从本次详情的原序卷列表一次统计，不增加站点请求。三类对象均必返，`total` 等于三类 `count` 之和，`total_size_mb` 为所有卷标称大小之和，不按本地文件去重，也不是待下载估算。`first`、`last` 是各类型按站点原序首次、末次出现的卷名，不依赖索引排序或 `is_last`，不表示出版先后或章节连续性。同名卷逐条计数；单卷时首尾同名，无卷时首尾均为 `null`。合法空书保留三类对象，所有计数及总大小均为零。

#### 5.2 书内卷检索

`search_volumes` 可直接用可信书链调用，不依赖先前搜索或详情会话。每次调用只走一次现有详情流程，服务端在本次完整卷列表上过滤、分页。这样减少客户端接收的数据量，但不承诺减少站点列卷成本；翻页是新的查询，不缓存跨请求快照。

1. 省略关键词即可浏览。显式 `keyword` 去首尾空白，空白报 41；只按卷名做不区分大小写的字面子串匹配，不使用正则或推断同义词。`type` 取 `all`（默认）、`volume`、`extra`、`serialized`。`indices` 为整数数组，省略不限，空数组不命中；匹配站点索引而非页内行号，连载只匹配起始话数。
2. 条件取交集，按原序保留每条记录，包括同名和相同索引的不同卷。`total` 为分页前匹配数。`page` 从 1 起，`page_size` 取 1–100，越界参数报 41；超过末页返回原总数和空列表，无匹配返回零总数。访问受限或目录损坏分别为 44、53，不能降级为空页。
3. 例如 `search_volumes({"book_url":"/c/aZ90.htm","keyword":"特別篇","type":"extra"})` 返回两条同名卷时，客户端根据卷资料选择其一，将该卷 `id` 原样传入 `volume_ids`。无可靠收录范围时不把某一话自动映射到整卷，不用卷名或分页位置提交。检索不调用 `plan`，不读取下载目录、检查配额或创建任务。

#### 5.3 共同下载输入

```json
{
  "book_url": "/c/aZ90.htm",
  "volume_ids": ["07", "09"],
  "format": "epub",
  "method": "refer",
  "use_pool": false,
  "vip": false,
  "multipart": "auto"
}
```

- `book_url` 加 `volume_ids` 或 `filters`，两者必须且只能给一个。ID 为非空字符串，保持大小写和前导零；空数组是明确空选。`filters` 支持 `type`（`volume/extra/serialized/all`）、整数数组 `indices`、非负 `max_size_mb`、正整数 `limit`。省略类型不限，索引非行号，空索引数组不匹配；拒绝空对象，全选显式用 `{"type":"all"}`。映射 `VolumeSelection` 后由 Engine 确认归属和顺序。
- 可选 `format=epub|mobi`（省略沿用配置及默认值）、`method=refer|direct`（默认 refer）、`use_pool=false`、`vip=false`、`multipart=auto|disable|try`（默认 auto；后两者分别设置 `disable_multi_part`、`try_multi_part`）。只允许固定枚举和服务允许的组合；要求 VIP 不保证实际使用 VIP 链接。拒绝路径、代理、回调、重试、并发、单账号比例、镜像、认证方式、账号和额外执行参数。
- `target_dir` 仅为相对根目录的书名目录，任务只暴露 `filename`。计划汇总为 `selected,pending,skipped` 数量；批次汇总为 `selected,completed,skipped,failed,cancelled`。批次与卷任务标识是不透明字符串，任务含 `task_id,batch_id,volume,state,phase,completed_bytes,total_bytes,filename,result`，未知总量为空。枚举状态沿用引擎值。跳过项保留卷、`skip_reason` 及适用的 `original_task_id,original_batch_id`。最终结果含 `first_failure`、各卷结果及 `cancelled_by_failure`，保留卷级警告。不要按卷名合并或根据字节数推断终态。

### 6. 编排与错误边界

- 书籍搜索、详情、书内卷检索及下载准备分别在一次调用内使用 `shared_auth(engine.get(DefaultAuthenticator), AuthRequest(...))`。书籍搜索通过 `DefaultCataloger.catalog` 查询，其余通过 `DefaultLister.list(ListRequest(book_url), auth)` 取得详情；显式取得本次身份和警告。仅预览与提交允许 `for_download=True`。配额只调用 `DefaultAccountManager.status(StatusRequest())`，不预先重复认证。进度与取消只验证服务访问权，不因站点登录失效而失去查询和收尾能力。
- `(method,use_pool)` 由服务端固定映射至 `ReferViaDownloader`、`DirectDownloader` 及各自 `Failover` 实现；同步 `engine.get(cls)`。一次工具调用只取一次详情，`await downloader.plan(identity.account, details, selection, options)`。预览只读取 `plan.view`；提交工具独立重建后立即 `await downloader.submit(plan)`，用回执而非预览猜测结果。只通过同引擎任一允许的下载器同步 `get_batch/get_task`、异步 `cancel_batch`；不为每个客户端驻留 `watch` 或 `wait`。
- 按 [MCP 工具错误规范](https://modelcontextprotocol.io/specification/2026-07-28/server/tools) 及 [旧版结构化结果](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) 使用 `structuredContent` 对象 `{data,warnings,error}`，附相同脱敏投影的 JSON 文本；成功 `error=null`，失败 `data=null`。警告为稳定标识和中文说明。未知工具、畸形协议报文由 SDK 返回 JSON-RPC 错误；工具输入错误及业务失败返回 `isError=true`，不将业务码当 HTTP 状态。调用取消独立传播。

| 条件 | 对外映射 |
| --- | --- |
| 参数缺失、越权或无效选择 | 41，安全字段名或固定原因，不回显输入 |
| 登录缺失或失效 | 21，停服、在服务机器 `kmdr login`、重启；执行期首因同样提供恢复提示 |
| 额度拒绝、无候选、账号忙、访问受限 | 保留 22、23、24、44；计划余额不足仅警告 |
| 无效计划、队列容量、路径冲突、记录不可用 | 46、47、48、49；47 另投影 `kind,required,available`，分别提示缩小范围或稍后重试；48 不要求客户端指定路径 |
| 初始化、请求、解析及其他业务错误 | 保留 11、51、53 等业务码和白名单诊断；内部异常统一 50，禁止原始异常链 |
| 查询到失败或取消终态 | 查询本身 `isError=false`，结果保留状态、首因和统计，不能自动重提 |

错误含 `code,reason,hint,diagnostic` 和适用详情。警告汇合认证、详情、计划或回执及本地策略，按标识去重。输出逐字段构造，不直接序列化对象、请求或异常；限制报文大小、禁用调试回显、原始访问日志与含参数的遥测，错误路径同样过滤。站点文字只作为不可信数据，不解释为命令或工具指令。

## Risks / Trade-offs

- [共享令牌可消耗全部池额度和取消他人批次] → 仅交给可信前端，泄露即停服重置；不因本机监听而免认证。
- [文件来源可能随站点变化] → 未列入的 CDN 默认拒绝，部署者核实后显式授权。离线测试不访问真实账号；单独授权的在线演练不代表所有来源可用。
- [文件系统及 Windows 重解析行为不同] → 用原生平台测试验证，不能安全约束的路径拒绝；记录环境不支持的测试，不把跳过作为通过。
- [旧版配置写回可能丢失服务字段] → 不能承诺旧写入器保留新字段；避免并行写入，升级后核对令牌，必要时重新配对。既有 EX-1 跨登录会话、EX-2 macOS 专项仍单列。

## Migration Plan

1. 停止旧进程，备份私有配置和下载目录。已有 2.0 默认安装无需迁移。旧脚本先收尾旧任务，不导入历史 ID 或日志。
2. 用支持版本安装 extra；在服务机器用 CLI 登录并确认镜像、凭证池与目录。启动后核对实际根目录，安全配置客户端请求头，先用查询和预览验证，显式提交后按标识查询。管理账号、镜像或令牌前先停服。
3. 回退前停止提交，查询并保存必要结果，等待或取消后停服，确认独占释放。撤销客户端访问配置，按需恢复默认安装或原版本；保留已有文件与断点，不恢复内存批次、不回滚已确认用量。备份含令牌，恢复后须检查并按需轮换。
