# 分层重构前置验证

本记录是阶段 1 的测试证据，不改写规格。基线：`b91410cafc8dd7e6beb7ef3352d3f940337d4d94`。派发工作区 HEAD 为 `22588ca`，开始时 `git diff --exit-code b91410c -- src tests` 为空；未切换分支。

## 1.1 导入前隔离

从仓库根目录执行，避免直接用未隔离的 `pytest` 或 `unittest` 加载旧模块：

```powershell
$env:PYTHONIOENCODING = 'utf-8'
$env:KMOE_USERNAME = 'fixture-sentinel-user'
$env:KMOE_PASSWORD = 'fixture-sentinel-password'
python -B -m tests.offline --collect-only -q tests
python -B -m tests.offline -q -rs tests
ruff check tests/offline.py tests/offline_support.py tests/test_offline_isolation.py
ruff format --check tests/offline.py tests/offline_support.py tests/test_offline_isolation.py
```

- Windows build 26300、Python 3.9.25 / pytest 8.4.2、Python 3.13.15 / pytest 9.1.1；两套依赖均为 aiohttp 3.13.5、aiofiles 24.1.0、Rich 13.9.4、yarl 1.20.1、Beautiful Soup 4.13.5；Ruff 0.14.14。
- 两个解释器各收集 90 项、执行 80 通过 / 10 跳过；仅原真实站点下载类按缺少凭证跳过，仍完整收集该模块。Ruff 检查及格式通过。
- 入口先清除 `KMOE_*`、继承的 `KMDR_*` 与代理变量，覆盖两个用户目录、配置/缓存/运行时、临时目录、`KMDR_TEST_DIR` 及默认下载 CWD，再导入应用。每次启动使用独立的临时根，分配独立锁标识；旧配置和后台日志各落到临时根内。`b91410c` 未实现跨进程引擎互斥；本项不启动、查询或解除任何真实锁。2.0 原生锁、Unix 及跨进程互斥不在此阶段验证。
- 验证用例检查旧版导入创建的 `.kmdr` 与保存的虚构账号、Cookie 和模拟地址；越界读取检查使用没有打开过的虚构目标（含配置、假锁和后台日志名），越界下载写入、外部 DNS/连接以及应用启动子进程均在审计钩子处拦截。模拟站点为内存路由，无网络传输。钩子是防误操作措施，不是安全沙箱；回环允许 Python 的异步 socketpair，系统 CA 和真实 TLS 握手均不参与。Windows Python 3.9 在清除凭证并切换目录后预热标准库平台查询；应用运行期间禁止启动子进程。

## 1.2 CLI 兼容清单

`python -B -m tests.offline --baseline -q tests/baseline/test_cli.py`：上述两个解释器各 **8 通过**。`--baseline` 用本地 Git 对象导出固定提交的 `src` 到隔离目录，每项断言导入的是导出副本。测试中的旧结果用来迁移比对，不要求 2.0 保留旧内部类型或已移除协议。

| 类别 | 原版实测结果 / 迁移边界 |
| --- | --- |
| 保留 | 无参数帮助、子命令帮助、`version`、`login`、`status`、`search`、前台 `download`/`--explain`、`config`、`pool add/remove/list/use/update`。各命令的完整选项组在 `test_cli.py::OPTION_GROUPS`；全局 `-v` 是详细输出，下载 `-v` 是卷选择；`-p` 由子命令解释，`config -b` 是镜像，`download -m` 是下载方式，均非随同名短选项移除。 |
| 默认与优先级 | 下载构造默认当前目录、EPUB、重试 3、并发 8；格式/重试等参数缺省为 `None` 时可从配置继承，显式 `-r 0` 优先；旧 argparse 的 `method=1`、`use_pool=False` 已非 `None`，即使配置包含冲突值也不覆盖。单账号按方式分 Refer / Direct，`-P` 优先命中 Failover 再代理相应实现。`search` 第 1 页、`pool add` 优先级 0、`pool list` 刷新并发 3。`--fast-auth` 对搜索/下载选缓存认证，不接管登录/状态。 |
| `config` 多操作 | 实际优先顺序为 `--base-url` → `--clear` → `--unset`/`--delete` → `--set` → `--list-option`；并非按 argv 出现顺序，也不逐个执行。清除全部选项与仅删除一个已用第二个选项区分。作为兼容对照。 |
| `profile` 待修复 | argparse 的 `profile` 和 `pool` 共用子命令解析器，但旧入口仅检查 `command == "pool"`；`profile list` 退出 0、只显示总帮助，不调用凭证池管理。2.0 要规范化别名后分派，不能把旧缺陷当兼容要求。 |
| 交互及码值 | 交互缺密码提示时使用隐藏输入；按展示行号选书和卷，参数按卷索引，样本分别用行号 2 / 索引 20 选择同一卷；无交互能力或 log 模式不询问。普通参数语法错误退出 2，旧 toolcall 参数错误退出 1 / 负载业务码 13；捕获到缺交互 43 或失效凭证 21 时旧 toolcall 进程级返回 0，不能把它等同业务成功。 |
| 完成回调 | 去掉两端空白，用 `b.*` 与 `v.*` 格式化，调用原 shell 入口一次；未配置、空白或非字符串不生成回调。测试只检查调用边界，不执行实际 shell。 |
| 明确移除 | `download -b/--background`、`progress <task_id> [--wait]`、`--mode toolcall`、搜索 `-m/--minimal` 及 NDJSON，旧后台日志和标识不迁移。后台调用以替身返回 ID/PID；旧 `progress` 查缺失测试日志，3.13 负载码 45、3.9 的旧注解 `dict | None` 在导入时触发 `TypeError`，负载码 50，作为历史对照。 |

入口、分派、参数及回调已离线验证；登录与状态查询不发送实际请求，搜索使用替身验证页码及共享认证，不承诺站点响应与真实 TTY 行为。

## 1.3 预估与下载前检查

`python -B -m tests.offline --baseline -q tests/baseline/test_preview.py`：两套解释器各 **6 通过**。相同选择含已有卷 8 MB 和缺失卷 4 MB：预估 4 MB、实际检查 12 MB；五组均断言预览不取源、不传输、不创建目标或报告下载进度。预览池模式允许按需刷新账号并尝试保存，不预留或结算。

| 账号 | 旧预览可用额度 | 实际结果 |
| --- | --- | --- |
| 单账号，已知 6 MB / 已知 0 MB | 6 / 0，零不混同未知 | 交互询问按 12 MB 计算且默认拒绝，拒绝零取链；非交互发警告后继续。 |
| 单账号，未知 | `None` | 无余额不足确认，继续由站点/替身决定；普通与 VIP 可用量、扣已用和未同步估算另测为 17 MB。 |
| 池，主 9 MB、活跃备选 6 MB、禁用账号 100 MB | 15 MB | 计主账号一次、排除禁用项；预览不刷新新鲜记录；实际成功后结算 4 MB，已有卷不扣费，预留清零。 |
| 池，活跃备选未知 | `None` | 预览刷新该备选一次，替身仍未知，保存后未按旧余额或零执行不足确认；实际仍只结算新卷。 |

实际跑旧 Refer 和池包装，缺失卷取链及传输各一次，保留已有卷字节，旧汇总完成 1、跳过 1。池内谁结算可能受并发预留影响，仅固定结算总量；真实配额和不同账号的远端状态未验证。

## 1.4 部分失败与漏计复现（仅阶段对照）

`python -B -m tests.offline --baseline -q tests/baseline/test_batch_failure.py`：两套解释器各 **2 通过**。对同一批选两卷、并发 2、传输重试 0；卷 2 的模拟数据等卷 1 原始异常触发才吐出，确保其在失败后仍落盘。

| 卷 1 注入位置 | 旧 NDJSON 最终结果 |
| --- | --- |
| 模拟文件响应 `raise_for_status` 抛出虚构 `OSError` | `code=0, total=2, completed=1, failed=1, skipped=0`，卷 1 有失败进度。 |
| Refer 在格式化文件名时抛出虚构 `OSError`（进度回调尚未开始） | `code=0, total=2, completed=1, failed=0, skipped=0`；卷 1 无进度、无取链、无目标文件，分类总和小于总卷数。 |

两组均断言批处理诊断收到同一个原始异常对象，保留真实 Refer 执行帧和注入点帧；不把异常文本解析为成功/失败依据。阶段 7 应复用两种输入，改验卷终态、首因及同批取消；不能把旧 `code=0`、漏计或失败后继续当要求。分片最终错误按后续任务验证。

## 1.5 历史配置原始字节

```powershell
foreach ($tag in 'v1.0.0','v1.2.5','v1.3.0') {
    python -B -m tests.offline --history $tag -q tests/baseline/test_history_config.py
}
python -B -m tests.offline --baseline -q tests/baseline/test_history_config.py
```

G1 返工前，三份 UTF-8 正例的字节也能严格按 GBK 解码并解析成不同的 JSON；仅按文件名挑选编码漏检了这个问题。新增断言在旧样本上实测 **3 失败、8 通过**，恰好拦住这三份。返工只把六份正例的中文路径统一从 `C:/离线下载/样本` 改为 `C:/离线下载/样本书`，保留原有三类结构、双编码和池中文备注；三个反例的字节不变。

测试先对同一份原始字节分别严格解码为 UTF-8 和 GBK，再用 JSON 解析；候选结果只由字节决定，最后才检查样本标注并运行历史读取器。以下分类在两套解释器上均得到验证：

| `fixtures/config/` 样本 | UTF-8 | GBK | 有效 JSON 语义 |
| --- | --- | --- | --- |
| `cookie-only`、`mirror`、`pool` 的 `.utf-8.bin` | 成功 | `UnicodeDecodeError` | 各 1 个，均包含原样中文 |
| 相同三类的 `.gbk.bin` | `UnicodeDecodeError` | 成功 | 各 1 个，与对应 UTF-8 样本的整个 JSON 相同 |
| `ambiguous.bin` | 成功，`x/é` | 成功，`x/茅` | 2 个且相互冲突 |
| `damaged-json.bin` | `JSONDecodeError` | `JSONDecodeError` | 0 个 |
| `damaged-encoding.bin` | `UnicodeDecodeError` | `UnicodeDecodeError` | 0 个 |

所有账号、Cookie、文件与站点值均为虚构；二进制样本不转换换行。返工后两套解释器的四份快照均为 **11 通过**（每个解释器 44 通过）。

| 原读取器 | 读取字段与行为 |
| --- | --- |
| v1.0.0 (`2b9d303`) | 仅 `option`、`cookie`，忽略镜像、用户名、池；旧 `requests.Session` 只在导入处提供禁止实例化的替身，配置逻辑未替换。 |
| v1.2.5 (`d3b7206`) | 能读取 `option`、`cookie`、`base_url`，忽略用户名与池。 |
| v1.3.0 (`18b20f1`) | 五类字段均保留，按旧模型恢复账号数据（含中文备注、优先级与额度）；尚无 `quota_known`。 |
| `b91410c` | 五类字段均保留，样本未保存 `quota_known` 时取默认 `True`；仅有 Cookie 时没有补造用户名和池。 |

四个读取器均使用旧版真实 `Configurer` 构造与字段映射；测试只为未显式设置编码的 `open` 注入等效 UTF-8/GBK 默认值并绕过单例缓存，不改系统编码或生产逻辑。旧版不会主动诊断歧义；解析/解码失败时此次读取不覆盖原文件。用 ASCII JSON 转义作为后续写回样本：两种编码都可以解码，解析得到的是相同语义，原读取器读出的共有字段也相等。2.0 选择编码、拒绝冲突、写回与真实历史安装产物另验，不在此项声称通过。

## 1.6 已有文件和续传布局

```powershell
python -B -m tests.offline --baseline -q tests/baseline/test_download_layout.py
foreach ($tag in 'v1.2.0','v1.2.5') {
    python -B -m tests.offline --history $tag -q tests/baseline/test_download_layout.py::test_real_earlier_name_or_split_layout
}
```

两套解释器各：基线 **10 通过**、v1.2.0 和 v1.2.5 各 **1 通过**。v1.2.0 各有一条旧 `aiohttp.ClientSession` 继承的弃用警告，无失败；历史导入只替换不参与场景的缓存/弃用装饰器。`fixtures/download/` 仅有合成字节，测试按固定名称布置文件树，运行真实旧读写、分片偏移及合并。

| 布局 / 模式 | 实测及迁移边界 |
| --- | --- |
| 基线已有目标 | `书：样本／A/[Kmoe][书：样本／A][卷？1].epub` 已有时，Refer/Direct、单流/分片都跳过，不取源、探测、覆盖或执行完成回调。同名临时文件也保持原样。 |
| 基线单流 `<目标>.downloading` | Refer 普通模式从头覆盖，Refer VIP 和 Direct 显式单流用实际临时长度请求 `Range: bytes=3-`；同时启用尝试分片和禁用分片时禁用优先。Direct 探测缺 `Content-Range` 后回退不续接旧单流前缀。每次成功只调一次替身回调，实际临时文件已改名为最终目标。 |
| 基线分片 | 探测 `bytes=0-0`，第一片 `.mp.001.downloading` 已完整则不请求，第二片 `.mp.002.downloading` 从有效偏移发 `bytes=6-7`；合并到 `.mp.downloading` 后发布并清理当前分片，保留独立单流临时文件。测试将分片大小缩为四字节，不改变布局或偏移计算。 |
| v1.2.0 非法字符命名 | 实际输出 `书_样本_A/[Kmoe][书_样本_A][卷_1].epub`；基线采用全角字符，旧命名不算当前已有目标。同一下载下验证不改名、不删除、不覆盖旧文件。 |
| v1.2.5 分片 | 实际读取 `.001.downloading` 的前三字节，经 HEAD 取得大小再请求 `bytes=3-7`，合并后旧分片被该旧版正常清理；现代 `.mp.001.downloading` 不参与该次下载。基线同样不把旧 `.001.downloading` 合入现代分片，也不改名、不删除它。 |

以上固定原有模式各自的续传条件，不新增跨布局、跨版本或跨账号续传，也未验证真实服务器的范围支持或文件完整性增强。

## 首波复核结果

使用 1.1 的两套环境和伪凭证哨兵，分别执行一次收集、两次独立进程全量运行：

```powershell
python -B -m tests.offline --baseline --collect-only -q tests
python -B -m tests.offline --baseline -q -rs tests
python -B -m tests.offline --baseline -q tests
ruff check tests/offline.py tests/offline_support.py tests/test_offline_isolation.py tests/baseline
ruff format --check tests/offline.py tests/offline_support.py tests/test_offline_isolation.py tests/baseline
git diff --exit-code b91410c -- src
```

两个解释器各收集 **127** 项，每次运行均为 **117 通过、10 跳过**；仅原真实站点下载类跳过。Ruff 及生产源码零差异检查通过。未运行真实站点、真实账号、真实目录、原生独占、Unix 系统、发布安装产物或阶段 2 以后的验收。

G1 的 1.5 返工后，使用同一两套环境及伪凭证哨兵再次全量收集并执行，各 **127 收集、117 通过、10 跳过**；Ruff 检查及格式复验均通过，`src` 仍与 `b91410c` 无差异。
