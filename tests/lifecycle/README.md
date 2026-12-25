# 引擎作用域复验

在仓库根目录、两个 Python 环境中分别运行。每条命令使用独立解释器，不在测试内另起进程。

```powershell
python -B -m tests.offline -q tests/lifecycle
python -B -m tests.offline -q tests/lifecycle/check_cold.py
python -B -m tests.offline -q 'tests/lifecycle/check_legacy.py::test_legacy_mirror[missing]'
python -B -m tests.offline -q 'tests/lifecycle/check_legacy.py::test_legacy_mirror[stored]'
python -B -m tests.offline -q tests/lifecycle tests/accounts tests/gateway tests/contracts
python -B -m tests.offline --collect-only -q tests
python -B -m tests.offline -q -rs tests
python -B -m tests.offline --baseline -q -rs tests/baseline
```

- `check_cold.py` 在导入前观察配置文件的打开操作；使用隔离后的默认主目录。空进出和显式获取可选实现不载入存储、凭证池、会话、站点客户端或终端模块。
- `check_legacy.py` 保留两个旧节点名，分别验证无配置和已有配置时的新命令入口。导入、帮助、版本、获取配置组件及构造显式书链请求均不开配置。并发首次读取和后续重复读取总共只尝试打开配置一次，只读且不受书链影响。缺失时默认配置由临时文件原子发布。测试用隔离样本的一次 `Path.read_bytes()` 校准审计序列：CPython 3.9 的 `opener` 额外触发一次底层 `os.open`，两层都核对只读标志。
- `test_scope.py` 用各用例独立的临时目标验证同进程竞争、异步作用域、组件构造计数、循环依赖、失败重试、跨循环拒绝、进入取消及重复退出。锁名由规范目标与系统用户决定，不让应用按测试环境变量另选锁。
- `test_resources.py` 对真实配置和账号存储控制线程交接时序，对真实会话和网关控制工厂或关闭时序，不发送请求。覆盖单等待者取消、竞争时只初始化一次、失败回收、拒绝迟到结果、逆序收尾和异常退出。
- `test_pool.py` 使用真实池、账号和配置依赖，验证不提前建池、同作用域单例、重启后隔离、失败重试、单等待者取消以及关闭次序。

这些用例不验证跨进程、跨登录会话或异机行为。固定历史源码另跑，不以历史结果替代当前实现的回归。

## 5.10、5.13、5.17 有效参数、持久化与连接

```powershell
python -B -m tests.offline -q --tb=short tests/lifecycle/test_download_parameters.py tests/lifecycle/test_download_binding.py tests/lifecycle/test_config_writes.py tests/lifecycle/test_proxy_options.py
```

Windows、CPython 3.9.25 和 3.13.15：上述四个文件随当前源码的 947 项离线联测执行，两个环境中这四组专项均通过。此结果仅覆盖这些专项，不代表整个联测套件通过。

- 数值专项核对显式覆盖、缺省、非法值、并发首次读取以及列表刷新并发。配置修复同时核对 JSON 类型与重启结果，避免 `false` 与 `0` 被当成同一个值。
- 跨层专项使用真实计划、池预览、调度和池模式 Refer 策略，以内存替身代替镜像探测、取源与文件传输。已存并发为 3、临时覆盖为 1；规划后修改并发、重试和代理，核对首次提交的消费者与实际会话仍使用原设置。已选定直连的计划也不继承后来的代理。
- 写入专项在同目录临时文件关闭后阻塞第一次 `os.replace`，交错重复取消、同账号与另一账号变更、排队保存及引擎退出。分别放行成功或注入替换失败，核对替换顺序、脏快照重试、独占释放、重启读回和任务回收。
- 连接专项记录真实会话构造参数，以内存协议响应交错相同代理地址、不同认证信息和直连。检查配置与计划视图、警告、业务错误和日志不含虚构密码。

### 5.7 历史读写对照（不是当前源码测试）

```powershell
foreach ($tag in 'v1.0.0','v1.2.5','v1.3.0') { python -B -m tests.offline --history $tag -q tests/compat_accounts/check_history.py }
python -B -m tests.offline --baseline -q tests/compat_accounts/check_history.py
```

Windows、CPython 3.13.15：以上四版分别 8 项通过。UTF-8、GBK 两种编码均核对完整 JSON；旧版本重写会丢弃镜像确认扩展。当前实现对这些重写结果的处理需另用 `python -B -m tests.offline -q tests/accounts/test_confirmed_mirror.py tests/accounts/test_roundtrip.py` 验证。

## 5.6 同进程独占专项（部分验证）

```powershell
python -B -m tests.offline -q -rs tests/lifecycle/test_exclusive.py tests/lifecycle/test_scope.py::test_cancellation_during_thread_acquisition_waits_for_release tests/lifecycle/test_scope.py::test_repeated_exit_with_cancellation_keeps_exclusive_until_finished
ruff check --no-cache src/kmdr/engine/_runtime/exclusive.py tests/lifecycle/test_exclusive.py
ruff format --check --no-cache src/kmdr/engine/_runtime/exclusive.py tests/lifecycle/test_exclusive.py
```

- 使用隔离后的默认主目录观察八个候选者只有一个进入、七个返回 14，持有及释放后根部不增加文件。其余配置均在单例私有临时目录中。切换工作目录后相对别名仍竞争同一目标，两个不同目标能同时保存各自的值。已有的取消用例分别把取锁线程和退出收尾停在受控位置，验证取消未提前解锁、收尾完成后可重开。
- Windows 原生分支验证普通路径末尾点、空格及扩展前缀的双向竞争。普通别名首次保存后核对真实文件和内容。带扩展前缀的字面尾点、尾空格目标按独立名称取锁，验证不会误指已存在的普通文件；不向这种扩展路径写入。真实相对符号链接验证共享独占权、保存后链接保留，改指后目标检查失败、写入返回 `SAVE_FAILED`，退出重试也不改动任一文件。无创建链接权限时报告 `WinError 1314` 跳过，不能计作通过。
- 锁初始化错误的原生证据是向当前测试的互斥名附加非法分隔符，实际执行 `CreateMutexW` 失败并返回业务码 11。`PermissionError` 和 `OSError` 另在锁工厂边界注入，只验证异常映射，不代表做过 ACL 实验。没有变更系统账号、登录会话或权限设置。

### Windows 同会话双解释器：双向竞争与正常释放已通过

T 和 Planner 分别在 Windows build 26300、同一系统账户和登录会话下，使用 Python 3.9.25 和 3.13.15 执行以下命令。两个环境的结果一致：

| 命令 | 结果 |
| --- | --- |
| `python -B -m tests.offline_pair_probe` | 无引擎的隔离设施验证通过，不计作真实锁竞争证据。 |
| `python -B -m tests.offline -q tests/test_offline_pair.py tests/test_offline_isolation.py` | 外层启动与回收加固后，每次 24 项通过。新增 4 项均用 mock 模拟第二角色包装失败、`Popen` 失败、读线程启动失败及回收等待超时，不是真实进程崩溃测试。 |
| `python -B -m tests.offline_pair` | 同一对独立 PID 交换角色，真实引擎两轮竞争和正常释放均通过，双方最终正常退出。 |

首轮 A 持有共享目标，B 竞争返回 14，未打开或创建共享配置，仍可保存并读回私有配置。A 正常退出引擎后，原持有进程仍在运行；B 随即取得独占，保存 `retry=22` 并重启引擎读回。第二轮角色互换，A 竞争同样返回 14，未打开或改写已有共享配置。B 释放独占后进程仍在运行，A 取得独占后先读回 `22`，再写入 `21` 并重启引擎读回。

`tests.offline_pair_probe` 和 `tests.offline_pair` 是零参数固定入口，必须使用非优化模式，不单独运行 `check_pair.py`。外层负责隔离、协调、限时和回收；这些测试守卫不是操作系统沙箱。以上是此前仅验证 Windows 正常退出的记录。

### 5.6 本轮：Windows 与 Linux 同会话正常释放及异常终止

在仓库根目录使用安装好依赖的解释器，依次运行：

```sh
python -B -m tests.offline -q tests/lifecycle/test_exclusive.py tests/lifecycle/test_scope.py tests/lifecycle/test_config_writes.py tests/test_offline_pair.py tests/test_offline_isolation.py
python -B -m tests.offline_pair_probe
python -B -m tests.offline_pair
```

Windows 3.9、3.13 及 WSL2 Ubuntu 22.04 普通用户 3.10 均通过隔离探针和两组真实进程测试。Linux 在 `/tmp` 下创建当前用户私有目录，不从环境指定路径。第一组仍由两个独立进程交换持有者。第二组使用新的临时目录和两个新进程：A 持锁，B 确认占用返回 14、共享配置未被访问且私有配置仍可保存。外层此时才让 A 在引擎作用域内调用 `os._exit(86)`，不运行清理；确认退出码为 86 后，B 必须无需清理锁文件即可获取独占、保存并重启读回。普通退出或其他错误码均不算通过。

本轮不模拟不同登录会话、注销后进程存活或 macOS 专项，见变更的 EX-1、EX-2。
