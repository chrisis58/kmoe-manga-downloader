# Kmoe Manga Downloader

[![PyPI Downloads](https://static.pepy.tech/badge/kmoe-manga-downloader)](https://pepy.tech/projects/kmoe-manga-downloader) [![PyPI version](https://img.shields.io/pypi/v/kmoe-manga-downloader.svg)](https://pypi.org/project/kmoe-manga-downloader/) [![Unit Tests](https://github.com/chrisis58/kmdr/actions/workflows/unit-test.yml/badge.svg)](https://github.com/chrisis58/kmdr/actions/workflows/unit-test.yml) [![Validate Mirrors](https://github.com/chrisis58/kmoe-manga-downloader/actions/workflows/validate-mirrors.yml/badge.svg)](https://github.com/chrisis58/kmoe-manga-downloader/actions/workflows/validate-mirrors.yml) [![Interpretor](https://img.shields.io/badge/python-3.9+-blue)](https://www.python.org/) [![License](https://img.shields.io/badge/License-MIT-green)](https://github.com/chrisis58/kmdr/blob/main/LICENSE) [![GitHub stars](https://img.shields.io/github/stars/chrisis58/kmdr?style=social)](https://github.com/chrisis58/kmdr)

`kmdr` 可通过前台命令、Python 异步接口或[可选的个人 MCP 服务](docs/mcp.md)查询 [Kmoe](https://kxx.moe/) 并下载指定卷。本文描述 2.0 开发版，已发布版本请查阅对应标签的文档。

> **从 1.x 升级前**：用原版本收尾后台任务，停止所有旧进程，备份私有配置和下载目录。2.0 不再提供旧后台、日志查询、`toolcall` 或 NDJSON。跨进程调用可改用 MCP，但不能沿用旧脚本或任务 ID。见[迁移和回退指南](docs/migration-2.0.md)。下方动图为旧版界面参考。

<table style="min-width: 600px;">
  <tbody>
    <tr>
      <td style="text-align: center;" width="100">
        交互模式
      </td>
      <td style="text-align: center;">
        <img src="assets/kmdr-demo.gif" alt="kmdr 使用演示" />
      </td>
    </tr>
    <tr>
      <td style="text-align: center;" width="100">
        日志模式
      </td>
      <td style="text-align: center;">
        <img src="assets/kmdr-log-demo.gif" alt="kmdr 日志使用演示" />
      </td>
    </tr>
  </tbody>
</table>

## ✨功能特性

- **现代化终端界面**: 基于 [rich](https://github.com/Textualize/rich) 构建的终端用户界面（TUI），提供进度条和菜单等现代化、美观的交互式终端界面。
- **账号与配置**：保存登录状态和下载设置，按需刷新凭证池中的额度与状态。
- **下载**：可预览、并发下载、按来源能力续传。已存在的目标会跳过。
- **Python 调用**：在一个引擎内查询、规划、交错提交多批，分别观察、等待或取消。见[无终端预览](examples/engine_preview.py)和[批次调用](docs/migration-2.0.md#进程内调用)。
- **MCP 服务**：可信客户端可以检索卷、预览、提交、重连查询和整批取消。文件保存在服务机器，所有客户端共享本机登录与下载资源。见[首次接入和命令参考](docs/mcp.md)。

> [!IMPORTANT]
> 受服务端限制，普通用户使用默认的方式一进行下载时暂时无法进行分片下载以及断点重试。

## 🛠️安装应用

Python 3.9–3.14。要体验当前分支，在仓库根目录运行 `python -m pip install .`。要安装 PyPI 已发布版本：

```bash
pip install kmoe-manga-downloader
```

**可选 MCP 服务**需要 Python 3.11–3.14。普通命令、帮助及本机令牌管理不需要安装服务依赖。使用当前分支时，在仓库根目录运行：

```bash
python -m pip install ".[mcp]"
kmdr mcp serve --help
```

安装已提供该功能的发行版时，改用 `python -m pip install "kmoe-manga-downloader[mcp]"`。Python 3.9 和 3.10 的安装器可能跳过服务依赖；要启动服务，请换用受支持的解释器后重新安装。

## 📋使用方法

### 1. 登录 `kmoe`

首先需要登录 `kmoe` 并保存登录状态（Cookie）。

```bash
kmdr login -u USERNAME
kmdr search "书名"
```

把 `USERNAME` 换成你的账号。按提示输入密码时不会回显。显式 `-p` 可能把密码写入命令历史或进程列表。

如果登录成功，会同时显示当前登录用户及配额。

### 2. 下载漫画书籍

你可以通过以下命令下载指定书籍或卷：

```bash
# 先预览。仍会访问站点验证身份和读取详情，不会取下载链接或保存正文。
kmdr download -l https://kxx.moe/c/50076.htm -v 1-3 --explain
# 在当前目录下载第一、二、三卷
kmdr download --dest . --book-url https://kxx.moe/c/50076.htm --volume 1,2,3
# 下面命令的功能与上面相同
kmdr download -l https://kxx.moe/c/50076.htm -v 1-3
```

```bash
# 在目标目录下载全部番外篇
kmdr download --dest path/to/destination --book-url https://kxx.moe/c/50076.htm --vol-type extra -v all
# 下面命令的功能与上面相同
kmdr download -d path/to/destination -l https://kxx.moe/c/50076.htm -t extra -v all
```

#### 常用参数说明：

- `-d`, `--dest`: 下载的目标目录（默认为当前目录），在此基础上会额外添加一个为漫画名称的子目录
- `-l`, `--book-url`: 指定漫画的主页地址
- `-v`, `--volume`: 指定下载的卷，多个用逗号分隔，例如 `1,2,3` 或 `1-5,8`，`all` 表示全部
- `-t`, `--vol-type`: 卷类型，`vol`: 单行本（默认）；`extra`: 番外；`seri`: 连载话；`all`: 全部
- `-f`, `--format`: 卷格式，`epub`（默认）；`mobi`
- `-p`, `--proxy`: 代理服务器地址
- `-r`, `--retry`: 下载失败时的重试次数，默认为 3
- `-c`, `--callback`: 新文件完成后的本地命令（见[回调函数](#4-回调函数)的安全提示）
- `-m`, `--method`: 选择不同的下载方式，详情参考官网，`1`: 方式一（默认）；`2`: 方式二
- `--num-workers`: 最大下载并发数量，默认为 8
- `-P`, `--use-pool`: 启用凭证池进行下载 ![V1.3.0+](https://img.shields.io/badge/v1.3.0%2B-blue?style=flat-square)

> [!TIP]
> 用 `kmdr --help` 和 `kmdr download --help` 查看参数。`--mode log` 是前台文本输出，不是后台任务。

### 3. 查看账户状态

查看当前账户信息（账户名和配额等）：

```bash
kmdr status
```

### 4. 回调函数

前台下载每个新发布的文件触发一次回调。已存在或重复的目标不触发；回调出错会报告警告，不会删除已完成的文件。MCP 服务始终禁用回调，不修改本机保存的模板。

```bash
kmdr download -d path/to/destination --book-url https://kxx.moe/c/50076.htm -v 1-3 \
	--callback "echo downloaded"
```

> [!WARNING]
> 回调在本机 shell 中执行，模板没有 shell 转义。书名、卷名等来自远端，简单加引号也可能导致命令注入。只用可信的固定命令，不要插入不可信内容。已保存的回调同样会执行，可先用 `kmdr config --unset callback` 移除。

`{b.name}, {v.name}` 会被分别替换为书籍和卷的名称。常用参数：

| 变量名   | 描述           |
| -------- | -------------- |
| v.name   | 卷的名称       |
| v.pages  | 卷的页数       |
| v.size   | 卷的文件大小   |
| b.name   | 对应漫画的名字 |
| b.author | 对应漫画的作者 |

> [!TIP]
> 完整字段见[书卷模型](src/kmdr/kmoe/models.py)。

### 5. 持久化配置

重复设置下载的代理服务器、目标路径等参数，可能会降低应用的使用效率。所以应用也提供了通用配置的持久化命令：

```bash
kmdr config --set proxy=http://localhost:7890 dest=/path/to/destination
kmdr config -s num_workers=5 retry=2
```

只需要配置一次即可对之后的所有的下载指令生效。

> [!NOTE]
> 注意：这里的参数名称不可以使用简写，例如 `dest` 不可用使用 `d` 来替换。

同时，你也可以使用以下命令进行持久化配置的管理：

- `-l`, `--list-option`: 显示当前存在的各个配置
- `-s`, `--set`: 设置持久化的配置，键和值通过 `=` 分隔，设置多个配置可以通过空格间隔
- `-c`, `--clear`: 清除配置，`all`: 清除所有；`cookie`: 退出登录；`option`: 清除持久化的配置
- `-d`, `--delete`, `--unset`: 清除单项配置

> [!NOTE]
> 当前仅支持部分下载参数的持久化：`format` ,`num_workers`, `dest`, `retry`, `callback`, `proxy`

### 6. 凭证池与故障转移 ![V1.3.0+](https://img.shields.io/badge/v1.3.0%2B-blue?style=flat-square)

为了应对单账号配额限制或凭证失效导致的下载中断，`kmdr` 引入了凭证池功能。通过预先配置多个备用账号，应用可以在当前凭证不可用时，自动根据优先级策略切换至其他有效凭证。

#### 凭证池管理

- `add` (添加账号): 支持设置账号优先级 (`order`)，用于后续的自动化调度，值越小优先级越高。

  ```bash
  kmdr pool add -u <username> [-p <password>] [-o 0] [-n "备注"]
  ```

- `list` (查看列表): 使用表格展示所有已保存账号的详细信息。支持使用 `-r` 选项以强制刷新所有账号信息。

  ```bash
  kmdr pool list [-r] [--num-workers 3]
  ```

- `use` (切换账号): 将指定账号设置为当前的全局默认账号。

  ```bash
  kmdr pool use <username>
  ```

- `update` (更新信息): 支持修改已存在账号的备注和优先级。

  ```bash
  kmdr pool update <username> [-n "新备注"] [-o 10]
  ```

- `remove` (移除账号): 从凭证池中删除指定账号。

  ```bash
  kmdr pool remove <username>
  ```

#### 启用下载的故障转移

在下载命令中添加 `-P` 或 `--use-pool` 参数即可启用故障转移机制。

```bash
kmdr download -l https://kxx.moe/c/50076.htm -v 1-5 --use-pool
```

> [!NOTE]
> 方式一（Refer）和方式二（Direct）都可搭配 `-P`。只有账号失效、额度限制或不可分配时才尝试其他账号；普通传输错误不会换号。备用账号成功不会切换默认登录。

<details>
<summary>展开以查看完整调度流程图</summary>

```mermaid
graph TB
    classDef default fill:#fff,stroke:#333,stroke-width:1px;
    classDef success fill:#e8f5e9,stroke:#2e7d32,stroke-width:2px,color:#1b5e20;
    classDef fail fill:#ffebee,stroke:#c62828,stroke-width:2px,color:#b71c1c;
    classDef step fill:#e3f2fd,stroke:#1565c0,stroke-width:2px;
    classDef logic fill:#fff9c4,stroke:#fbc02d,stroke-width:2px,stroke-dasharray: 5 5;

    Start([开始下载]) --> Sticky[优先使用默认的凭证]
    
    Sticky -- 成功 --> Success
    Sticky -- 失效或额度不足 --> Order0
    
    subgraph Scheduler [按 Order 值从小到大尝试]
        direction TB
        
        Order0[第一顺位: Order 最小的组<br/>（组内 RR 轮询）] 
        Order1[第二顺位: Order 次小的组<br/>（组内 RR 轮询）]
        OrderN[依次类推: Order 最大的组<br/>（组内 RR 轮询）]
    
        Order0 -- 本层全部失败 --> Order1
        Order1 -- 本层全部失败 --> OrderN
    end
    
    subgraph EndResult [ ]
        direction LR
        style EndResult fill:none,stroke:none
        
        Success([✅ 下载成功]):::success
        Failed([❌ 任务终止]):::fail
    end
    
    Order0 -- 成功 --> Success
    Order1 -- 成功 --> Success
    OrderN -- 成功 --> Success
    OrderN -- 全部失败 --> Failed
    
    class Start start
    class Sticky,Order0,Order1,OrderN step
```
</details>

### 7. 镜像源切换

为了保证服务的长期可用性，并让用户能根据自己的网络环境选择最快的服务器，应用支持灵活地切换镜像源。

当您发现默认源（当前为 `kxx.moe`）访问缓慢或失效时，可以通过 `config` 命令轻松切换到其他备用镜像源：

```
kmdr config --base-url https://mox.moe
# 或者
kmdr config -b https://mox.moe
```

**保存镜像是授信操作。** 除内置站点外，只有你明确设置并成功保存的当前镜像可接收应用凭证。核实协议、主机、端口再操作。旧配置中的自定义地址只表示偏好，书籍链接、跳转和探测成功都不授信。不要向陌生站点发送密码或 Cookie。

### 8. 启动 MCP 服务与管理令牌

在服务机器安装可选依赖，先按[首次接入指南](docs/mcp.md)核对私有配置和下载根目录。用 `kmdr login -u USERNAME` 保存站点登录，创建专用的 `books` 目录后启动：

```bash
kmdr mcp serve --dest ./books
```

保持服务前台运行。客户端使用 Streamable HTTP，默认地址 `http://127.0.0.1:8000/mcp`，每次请求都要用安全凭据存储中的令牌发送 `Authorization: Bearer …`。先验证工具发现，再[查询](docs/mcp-queries.md)和[预览](docs/mcp-downloads.md)，经用户确认再提交。保存回执，按标识[查询进度或取消整批](docs/mcp-progress.md)。跨机器访问须使用[可信 HTTPS 反向代理](docs/mcp-http.md)，不要对公网开放明文监听。

首次启动且尚未设置令牌时，服务会生成随机令牌并保存到 `~/.kmdr`。只有保存成功且输入和输出均连接本机交互终端时，才会自动展示一次。重启复用原令牌；重定向不会输出明文。配置和备份含未加密的秘密，须限制访问权限。

先按 `Ctrl+C` 并等服务完全退出，再按需选择本机管理命令。服务占用同一配置时，包括 `config -l` 在内的业务和管理命令都返回 14。

- 首次没看到令牌或需要重新配对：`kmdr mcp token show`。仅在交互终端显示，尚未设置时不创建。
- 需要撤销原令牌：`kmdr mcp token reset`。替换令牌，不显示新值。

令牌不是站点密码，但持有者可以使用整个凭证池的额度、查询和取消批次。只交给可信客户端，不要写入命令行、URL、日志或工单。**怀疑泄露时立即停服**，执行 `reset`，确认成功后用 `show` 取回新值，更新可信客户端再重启。重置失败时不要假定旧值已失效。`kmdr config --clear all` 也会移除令牌，但同时会清空登录、凭证池和其他设置。

## ⚠️ 声明

- 本工具仅作学习、研究、交流使用，使用本工具的用户应自行承担风险
- 作者不对使用本工具导致的任何损失、法律纠纷或其他后果负责
- 作者不对用户使用本工具的行为负责，包括但不限于用户违反法律或任何第三方权益的行为

---

<div align=center> 
💬任何使用中遇到的问题、希望添加的功能，都欢迎提交 issue 交流！<br />
⭐ 如果这个项目对你有帮助，请给它一个星标！<br /> <br /> 
<img src="https://counter.seku.su/cmoe?name=kmdr&theme=mbs" />
</div>
