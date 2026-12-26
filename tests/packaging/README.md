# 离线安装产物复验

## 推荐：从当前工作树构建后验证

准备与当前平台、Python 匹配的依赖 wheel 目录 `CACHE`，包含运行依赖、pytest、poetry-core、poetry-dynamic-versioning 及其传递依赖。只有准备依赖需要访问包索引；已有缓存时跳过第一步。MCP 缓存可以同时用于默认安装，反之可能缺少依赖。

```bash
# 依赖准备：按所需模式选一条，默认安装不需要 SDK。
python -m pip wheel --wheel-dir CACHE . pytest poetry-core "poetry-dynamic-versioning>=1,<2"
python -m pip wheel --wheel-dir CACHE ".[mcp]" pytest poetry-core "poetry-dynamic-versioning>=1,<2"
```

```bash
# 默认模式：CI 覆盖 Linux、Windows 和 macOS，Python 3.9、3.13。
python -B -m tests.packaging.verify CACHE
# 可选模式：仅 Python 3.11–3.14；CI 覆盖 Linux、Windows 的 3.11、3.14。
python -B -m tests.packaging.verify CACHE --mcp
```

每次独立排除缓存中的项目 wheel，禁用索引和 pip 配置，用当前工作树的 PEP 517 后端构建，在仓库外新建 venv、安装本次产物及 pytest、执行 `pip check` 和下述测试，退出时清理临时目录。`--mcp` 从产物自身的 `[mcp]` 声明安装依赖，不另外安装 SDK 来补齐缺失的声明。默认模式检查未安装 SDK、Pydantic、Uvicorn，即使缓存中有其 wheel 也不例外。

若构建后端只在较新解释器上可用，加 `--builder <构建用解释器绝对路径>`；当前项目是 `py3-none-any`，安装和执行始终用启动验证脚本的 Python 版本。缓存需同时配齐构建环境和目标环境的依赖。

## 已有产物时手动复现

使用当前工作树构建的单个项目 wheel、与目标 Python 和平台匹配的运行依赖及 pytest 的离线 wheel 目录。不要复用开发解释器、可编辑安装或旧版本源码。以下示例使用 PowerShell 7；`WHEELHOUSE` 指向已准备的本地目录，`RUNNER_TEMP` 指向源码树外的临时目录。两种模式分别从头执行，不能在同一个环境追加依赖。

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$mcp = $false  # 复验 extra 时改为 $true，并使用 Python 3.11 至 3.14。
$wheelhouse = (Resolve-Path $env:WHEELHOUSE).Path
$wheel = @(Get-ChildItem $wheelhouse -Filter 'kmoe_manga_downloader-*.whl' -File)
if ($wheel.Count -ne 1) { throw '请只提供一个当前构建的项目 wheel' }
$stage = New-Item -ItemType Directory -Path (Join-Path $env:RUNNER_TEMP ([guid]::NewGuid().ToString()))
$check = New-Item -ItemType Directory -Path (Join-Path $stage 'check')
Copy-Item -Recurse -Path tests,examples,pyproject.toml -Destination $check
$env:PYTHONPATH = $null
$env:PIP_CONFIG_FILE = $(if ($IsWindows) { 'nul' } else { '/dev/null' })
$env:PIP_NO_INDEX = '1'
python -m venv (Join-Path $stage 'venv')
$python = Join-Path $stage $(if ($IsWindows) { 'venv/Scripts/python.exe' } else { 'venv/bin/python' })
Push-Location $check
try {
    $project = $wheel[0].FullName
    if ($mcp) { $project = "kmoe-manga-downloader[mcp] @ $([UriBuilder]::new('file', '', -1, $project).Uri.AbsoluteUri)" }
    & $python -m pip install --no-index --only-binary=:all: --find-links $wheelhouse $project pytest
    & $python -m pip check
    $suite = @('-B', '-m', 'tests.offline', '-o', 'pythonpath=', '-p', 'tests.packaging.installed', '-q')
    & $python @suite tests/kmoe/check_isolation.py
    & $python @suite tests/lifecycle/check_mcp_entry.py
    & $python @suite tests/integration/check_headless.py
    $regression = @('tests/packaging/check_wheel.py', 'tests/integration', 'tests/scheduling', 'tests/accounts/test_roundtrip.py')
    if ($mcp) {
        & $python @suite --mcp tests/mcp/check_cold_service.py
        & $python @suite --mcp @regression tests/mcp/clients
    } else {
        & $python @suite @regression
    }
} finally {
    Pop-Location
}
```

## 验收依据

- 前三个冷节点各用独立解释器，分别验证协议不加载应用、帮助和缺依赖时不启动服务、无终端示例不加载 Rich。两种安装都不对这三个节点传 `--mcp`。可选模式再以独立解释器带 `--mcp` 启动实际服务，验证服务不依赖终端。
- 常规组通过发行包的 `console_scripts` 调用版本入口，核对输出、extra 条件和实际安装结果；同时复验 CLI 四组合、长生命周期多批次、调度与资源回收、三种历史配置的 UTF-8/GBK 往返。可选模式增加预登录、首次接入、令牌轮换与恢复 CLI，以及示例客户端的分页预览、确认提交、跨连接查询与取消、失败和历史淘汰。站点由离线替身或回环服务提供，使用虚构身份和隔离目录，不访问真实站点。
- `-o pythonpath=` 清除 pytest 的 `src` 注入。显式插件检查当前解释器、目录和注入设置，不提前导入应用或 SDK；退出时检查已加载的 `kmdr` 模块路径既属于本 venv 的 `site-packages/kmdr`，也存在于所装发行包的文件清单内。带 `--mcp` 的进程还对 SDK 的 `mcp` 模块做相同检查。不要只运行收集来代替上述测试。未加载插件时，原有协议与配置测试仍严格要求模块来自当前工作树的 `src`；安装验证不能替代当前源码回归或旧版读取对照。
