# 阶段 2：公共契约的离线复验

从仓库根目录执行。`tests.offline` 先隔离用户目录、临时目录和下载目录，清除站点凭证及代理，再导入应用。不要在同一 pytest 进程中合并冷导入节点，也不要为了启动子解释器而解除进程保护。

```powershell
$env:PYTHONIOENCODING = 'utf-8'
foreach ($v in '39','313') {
    $py = "$env:USERPROFILE\miniconda3\envs\kmdr-py$v\python.exe"
    foreach ($case in 'test_import[kmdr.kmoe.models]', 'test_import[kmdr.core]', 'test_import[kmdr.core.structure]',
                       'test_legacy_registration', 'test_public_example[shared_models]', 'test_public_example[engine_contracts]') {
        & $py -B -m tests.offline -q "tests/contracts/check_imports.py::$case"
        if ($LASTEXITCODE) { throw $case }
    }
    & $py -B -m tests.offline --collect-only -q tests
    if ($LASTEXITCODE) { throw '当前源码收集失败' }
    & $py -B -m tests.offline -q -rs tests
    if ($LASTEXITCODE) { throw '当前源码回归失败' }
    & $py -B -m tests.offline --baseline -q -rs tests/baseline
    if ($LASTEXITCODE) { throw '历史基线回归失败' }
}
```

当前源码默认收集本目录的 `test_*.py`。独立进程检查另列在 `check_imports.py`，不计入全套收集数。`--baseline` 只验证固定历史源码；本目录的 `conftest.py` 仅在指定历史快照时排除当时尚不存在的新契约测试，原有测试不受影响。

| 任务 | 证据 | 核对内容 |
| --- | --- | --- |
| 2.1 | `check_imports.py`、`test_models.py` | 三路首次导入、类型身份、入口延迟加载、注册表仅向当前引擎获取配置组件 |
| 2.2 | `examples/shared_models.py`、`test_models.py` | 交叠选卷、顺序、对象复用、独立进度 |
| 2.3 | `test_views.py`、`test_book_links.py` | 镜像来源、嵌套脱敏、只读配额、目录/详情/计划三入口的书链校验 |
| 2.4 | `test_queries.py` | 操作内认证共享、单等待者取消隔离、重复取消期间的异步收尾、查询替换与错误 |
| 2.5 | `test_execution.py` | 单卷交错调用、换号后仍使用原卷、成功、跳过、失败与取消 |
| 2.6 | `examples/engine_contracts.py`、`test_api.py` | 六类契约、账号与配置、计划归属、未提交不可查、两批跨实现查询、观察、等待与整批取消 |

`test_legacy_registration` 保留原节点名，验证迁移后的入口。`kmdr.main` 不加载引擎或终端；无论是否附带书链，CLI 注册表都只选择当前引擎的配置组件，书链不改写已保存的镜像。旧会话注册已移除；站点选择与凭证边界另见 `tests/gateway/test_query_origins.py` 和 `tests/gateway/test_legacy_mirror.py`。

`examples/offline_components.py` 是固定数据的内存替身。这里只验证调用方式和结果语义，不证明真实独占、持久化、站点请求、队列调度、限频或文件传输已经实现。
