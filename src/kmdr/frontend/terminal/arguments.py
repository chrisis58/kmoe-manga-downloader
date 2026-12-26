"""命令行语法不读取应用配置，也不持有上次解析的输入。"""

from argparse import ArgumentParser, Namespace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kmdr.engine import ConfigView


class _Parser(ArgumentParser):
    def error(self, message: str):
        # argparse 会将未知参数或错误取值原样插入消息，可能包含口令、代理或临时地址。
        hint = "请用 --help 核对当前命令的输入"
        for action in self._actions:
            if not action.option_strings:
                continue
            name = "/".join(action.option_strings)
            if message.startswith(f"argument {name}:"):
                hint = f"请检查 {name}：{action.help}"
                break
            if action.required and message == f"the following arguments are required: {name}":
                hint = f"请提供 {name}（{action.help}）"
                break
        super().error(f"参数无效或缺少必填项，{hint}")


def argument_parser() -> ArgumentParser:
    parser = _Parser(prog="kmdr", description="Kmoe 漫画下载器", epilog="独立子命令：kmdr mcp --help（启动 MCP 服务或管理令牌，不接受终端选项）")
    parser.add_argument("-v", "--verbose", action="store_true", help="启用详细输出")
    parser.add_argument("--mode", choices=["interactive", "log"], default="interactive", help="交互模式或日志模式")
    parser.add_argument("--fast-auth", action="store_true", help="搜索或下载时复用当前账号的本地活跃凭证，跳过在线预检")
    commands = parser.add_subparsers(title="可用的子命令", dest="command")
    commands.add_parser("version", help="显示当前版本信息")
    search = commands.add_parser("search", help="搜索指定的漫画")
    search.add_argument("keyword", help="要搜索的关键字")
    search.add_argument("-p", "--page", type=int, default=1, help="搜索结果的页码，默认为 1")
    _download_options(commands.add_parser("download", help="下载漫画或预览计划"))
    login = commands.add_parser("login", help="登录到 Kmoe")
    _credentials(login)
    status = commands.add_parser("status", help="显示账号信息及额度")
    status.add_argument("-p", "--proxy", help="代理服务器")
    config = commands.add_parser("config", help="配置下载器")
    config.add_argument("-l", "--list-option", action="store_true", help="列出配置")
    config.add_argument("-s", "--set", nargs="+", help="设置一个或多个 key=value 配置项，例如 num_workers=8")
    config.add_argument("-b", "--base-url", help="设置可信镜像站点的基础 URL，该站点将可接收登录凭证")
    config.add_argument("-c", "--clear", help="清除指定配置：all、cookie 或 option")
    config.add_argument("-d", "--delete", "--unset", dest="unset", help="删除特定下载选项")
    pool = commands.add_parser("pool", aliases=["profile"], help="管理凭证池")
    _pool_options(pool)
    return parser


def _credentials(parser: ArgumentParser) -> None:
    parser.add_argument("-u", "--username", required=True, help="用户名")
    parser.add_argument("-p", "--password", help="密码，省略时提示隐藏输入")


def _pool_options(parser: ArgumentParser) -> None:
    commands = parser.add_subparsers(title="凭证池操作", dest="pool_command", required=True)
    add = commands.add_parser("add", help="向池中添加账号")
    _credentials(add)
    add.add_argument("-o", "--order", type=int, default=0, help="优先级，数值越小优先级越高")
    add.add_argument("-n", "--note", help="账号备注")
    remove = commands.add_parser("remove", help="从池中移除账号")
    remove.add_argument("username", help="要移除的用户名")
    listing = commands.add_parser("list", help="列出池中所有账号")
    listing.add_argument("-r", "--refresh", action="store_true", help="刷新所有账号的状态和额度")
    listing.add_argument("--num-workers", type=int, default=3, help="刷新时使用的并发数，默认为 3")
    use = commands.add_parser("use", help="将池中指定账号设为默认")
    use.add_argument("username", help="要切换使用的用户名")
    update = commands.add_parser("update", help="更新池中指定账号的信息")
    update.add_argument("username", help="要更新的用户名")
    update.add_argument("-n", "--note", help="更新备注信息")
    update.add_argument("-o", "--order", type=int, help="更新优先级，数值越小优先级越高")


def _download_options(parser: ArgumentParser) -> None:
    parser.add_argument("-d", "--dest", help="保存路径，默认为当前目录")
    parser.add_argument("-l", "--book-url", help="漫画详情页 URL，省略时从关注列表中选择")
    parser.add_argument("-v", "--volume", help="卷索引，例如 1,2,3 或 1-5,8，all 表示全部；省略时按展示行号选择")
    parser.add_argument("-f", "--format", choices=["mobi", "epub"], help="漫画格式，默认为 epub")
    parser.add_argument("-t", "--vol-type", choices=["vol", "extra", "seri", "all"], default="vol", help="单行本（默认）、番外、连载或全部")
    parser.add_argument("--max-size", type=float, help="单卷大小上限（MB）")
    parser.add_argument("--limit", type=int, help="下载卷数上限")
    parser.add_argument("--num-workers", type=int, help="下载并发数，默认为 8")
    parser.add_argument("-p", "--proxy", help="下载代理服务器")
    parser.add_argument("-r", "--retry", type=int, help="传输失败重试次数，默认为 3，0 表示不重试")
    parser.add_argument("-c", "--callback", help="每卷下载完成后执行的命令，例如 echo {v.name} downloaded!")
    parser.add_argument("-m", "--method", type=int, choices=[1, 2], default=1, help="下载方法：1 为 Refer，2 为 Direct")
    parser.add_argument("--vip", action="store_true", help="尝试使用 VIP 链接下载")
    parser.add_argument("--disable-multi-part", action="store_true", help="禁用分片下载，优先于尝试启用分片")
    parser.add_argument("--try-multi-part", action="store_true", help="尝试启用分片下载")
    parser.add_argument("--fake-ua", action="store_true", help="使用随机 User-Agent")
    parser.add_argument("-P", "--use-pool", action="store_true", help="使用凭证池下载")
    parser.add_argument("--per-cred-ratio", type=float, default=1.0, help="凭证池内单个账号的最大并发比例，默认为 1.0")
    parser.add_argument("--explain", action="store_true", help="仅展示下载计划和预估，不执行下载")


def effective_download(args: Namespace, view: "ConfigView") -> Namespace:
    """仅合并公开选项。代理、回调和缺失数值的实际解析留给引擎。"""
    merged = Namespace(**vars(args))
    for key in ("dest", "format", "retry", "num_workers"):
        if getattr(merged, key) is None:
            setattr(merged, key, getattr(view, key))
    # 1.x 的方式、凭证池开关由命令本身决定，不从历史配置的同名字段继承。
    if merged.method is None:
        merged.method = 1
    if merged.use_pool is None:
        merged.use_pool = False
    return merged
