# 10.2 离线安装产物复验

推荐执行 `python -B -m tests.packaging.verify <本地依赖目录>`。目录需包含当前平台对应的运行依赖、pytest、poetry-core、poetry-dynamic-versioning 及其传递依赖的 wheel。脚本排除缓存中的项目 wheel，禁用索引和 pip 配置，使用当前工作树的 PEP 517 后端构建，在仓库外新建 venv，执行 `pip check` 和下面三组离线测试并清理临时目录。CI 仅在依赖准备步骤访问包索引。以下为已有产物时的手动复现方法。

若构建后端只在较新解释器上可用，加 `--builder <构建用解释器绝对路径>`；当前项目是 `py3-none-any`，安装和执行始终用启动验证脚本的 Python 版本。缓存需同时配齐构建环境和目标环境的依赖。

使用当前工作树构建的单个项目 wheel、与目标 Python 和平台匹配的运行依赖及 pytest 的离线 wheel 目录。构建与准备依赖是独立步骤。不要复用开发解释器、可编辑安装或旧版本源码。以下示例使用 PowerShell 7；`WHEELHOUSE` 指向已准备的本地目录，`RUNNER_TEMP` 指向源码树外的临时目录。分别在 Python 3.9 和受支持的较新版本执行。

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$wheelhouse = (Resolve-Path $env:WHEELHOUSE).Path
$wheel = @(Get-ChildItem $wheelhouse -Filter 'kmoe_manga_downloader-*.whl' -File)
if ($wheel.Count -ne 1) { throw '请只提供一个当前构建的项目 wheel' }
$stage = New-Item -ItemType Directory -Path (Join-Path $env:RUNNER_TEMP ([guid]::NewGuid().ToString()))
$check = New-Item -ItemType Directory -Path (Join-Path $stage 'check')
Copy-Item -Recurse -Path tests,examples,pyproject.toml -Destination $check
$env:PYTHONPATH = $null
python -m venv (Join-Path $stage 'venv')
$python = Join-Path $stage $(if ($IsWindows) { 'venv/Scripts/python.exe' } else { 'venv/bin/python' })
Push-Location $check
try {
    & $python -m pip install --no-index --find-links $wheelhouse $wheel[0].FullName pytest
    & $python -B -m tests.offline -o pythonpath= -p tests.packaging.installed -q tests/kmoe/check_isolation.py
    & $python -B -m tests.offline -o pythonpath= -p tests.packaging.installed -q tests/integration/check_headless.py
    & $python -B -m tests.offline -o pythonpath= -p tests.packaging.installed -q tests/packaging/check_wheel.py tests/integration tests/scheduling tests/accounts/test_roundtrip.py
} finally {
    Pop-Location
}
```

前两条测试各自使用全新解释器，保留协议不加载应用、无终端示例不加载 Rich 的检查。第三条通过发行包的 `console_scripts` 调用版本入口，核对输出与安装元数据；同时复验 CLI 四组合、长生命周期多批次、调度与资源回收、三种历史配置的 UTF-8/GBK 往返。站点由离线替身或回环服务提供，不运行真实站点用例。

`-o pythonpath=` 清除 pytest 的 `src` 注入。显式插件检查当前解释器、目录和注入设置，不提前导入应用；退出时检查所有已加载的 `kmdr` 模块路径既属于本 venv 的 `site-packages/kmdr`，也存在于所装发行包的文件清单内。不要只运行收集来代替上述测试。未加载插件时，原有协议与配置测试仍严格要求模块来自当前工作树的 `src`；安装验证不能替代当前源码回归或旧版读取对照。
