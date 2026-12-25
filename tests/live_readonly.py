"""独立联网检查，每轮须另获授权。--live-readonly 仅预览；--live-download-4 实际下载指定卷四次。"""

import asyncio
import logging
import os
import sys
from collections import Counter
from contextlib import contextmanager
from ipaddress import ip_address, ip_network
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

SRC = Path(__file__).resolve().parents[1] / "src"
MIRRORS = {"https://kxx.moe", "https://kxo.moe", "https://koz.moe", "https://mox.moe"}
BOOK = "/c/51044.htm"
KEYWORD = "柯南"
LOGIN = ("POST", "/login_act.php")
SEARCH = f"/l/{KEYWORD},all,all,sortpoint,all,all,none/1.htm"
REFER = "/getdownurl.php"
DIRECT = "/dl/51044/2202/1/2/0/"
MODES = ("refer 单账号", "direct 单账号", "refer 池", "direct 池")
MAX_BYTES = int(0.6 * 1024 * 1024)


def require(condition, message):
    if not condition:
        print(message, flush=True)
        raise RuntimeError


_FAKE_IP = ip_network("198.18.0.0/15")


class Guard:
    """按实际请求限制路由和次数，包括网关和 HTTP 库的自动重试。"""

    def __init__(self, download):
        self.download = download
        self.calls = Counter()
        self.login = "未发出"
        self.stage = "隔离初始化"
        self.results = dict.fromkeys(MODES, "未测")
        self.active = None
        self.next_url = None
        self.direct_origin = None
        self.seen = set()

    def allow(self, key, limit=1):
        require(self.calls[key] < limit, "拒绝额外请求。")
        self.calls[key] += 1

    def start(self, mode):
        require(self.download and self.results[mode] == "未测" and self.active is None, "下载未获放行。")
        self.active = mode
        self.results[mode] = "失败"
        self.direct_origin = self.next_url = None
        self.seen.clear()

    def observe_source(self, url):
        self.next_url = url

    def authorize(self, request):
        url = request.url
        key = (request.method, url.path)
        origin = str(url.origin())
        site = origin in MIRRORS
        cookie = bool(request.headers.get("Cookie"))
        require(url.scheme == "https" and url.user is None and request.ssl is True and request.proxy is None, "拒绝不安全的连接。")
        require(not any(h in request.headers for h in ("Authorization", "Proxy-Authorization", "Range")), "拒绝额外认证或范围请求。")
        if self.next_url is not None:
            require(self.active and request.method == "GET" and url == self.next_url and url not in self.seen, "文件地址不匹配或重复。")
            require(not cookie or origin == self.direct_origin, "拒绝跨域凭证。")
            require(not site or not url.path.lower().startswith(("/dl/", REFER, "/login", "/my.php")), "拒绝重复取源或登录跳转。")
            self.next_url = None
            self.seen.add(url)
            self.allow((self.active, "跳转文件"), 6)
            return "文件"
        require(site, "拒绝非内置镜像。")
        if key == ("HEAD", "/login.php") and not cookie:
            self.allow((self.stage, origin, "选站"))
            return "选站"
        if self.active is None:
            require(key in {LOGIN, ("GET", "/my.php"), ("GET", SEARCH), ("GET", BOOK), ("GET", "/data_book.php")}, "未授权的站点请求。")
            if url.path in (SEARCH, "/my.php"):
                require(cookie, "认证查询缺少身份。")
            self.allow(key)
            return "站点"
        require(cookie and request.method == "GET", "取源身份或请求方式不符。")
        self.allow((self.active, "入口"))
        if self.active.startswith("refer"):
            expected = {"b": "51044", "v": "2202", "mobi": "2", "vip": "0", "json": "1"}
            require(url.path == REFER and len(url.query) == len(expected) and dict(url.query) == expected, "Refer 参数越界。")
            return "Refer"
        require(url.path == DIRECT and not url.query, "Direct 参数越界。")
        self.direct_origin = origin
        self.seen.add(url)
        return "Direct"

    async def check(self, request, handler):
        from yarl import URL

        kind = self.authorize(request)
        self.calls[kind] += 1
        if request.method == "POST":
            self.login = "已尝试，未确认送达"
        response = await handler(request)
        if request.method == "POST":
            self.login = "已发出且收到响应"
        if response.status in (401, 403, 429):
            response.close()
            require(False, "认证、访问限制或频率限制，停止。")
        if kind in ("Direct", "文件"):
            try:
                if response.status in (301, 302, 303, 307, 308):
                    self.next_url = request.url.join(URL(response.headers["Location"])).with_fragment(None)
                elif response.status == 200:
                    self.allow((self.active, "正文"))
                    self.calls["正文"] += 1
                    require(response.content_length is None or 0 < response.content_length <= MAX_BYTES, "文件响应长度越界。")
                else:
                    print(f"文件响应 HTTP {response.status:d}。")
            except BaseException:
                response.close()
                raise
        return response

    def report(self):
        c = self.calls
        print(f"登录请求：{self.login}；Refer 取源尝试 {c['Refer']}；Direct 入口尝试 {c['Direct']}；后续文件请求 {c['文件']}；正文响应 {c['正文']}。")
        if self.download:
            for mode, result in self.results.items():
                print(f"{mode}：{result}")


@contextmanager
def restricted_http(guard, *, connections=1):
    from aiohttp import ClientResponse, ClientSession, ClientTimeout, TCPConnector
    from yarl import URL

    class CheckedConnector(TCPConnector):
        # 系统 DNS 可能由本机网络工具映射到测试地址段。只有在内置镜像也使用该
        # 映射时，才接受同一地址段的 HTTPS 域名；不放行 IP 字面量或私网目标。
        mapped = False

        async def _resolve_host(self, host, port, traces=None):
            records = await super()._resolve_host(host, port, traces)
            mirror = f"https://{host}" in MIRRORS and port == 443
            for record in records:
                address = ip_address(record["host"])
                ip = getattr(address, "ipv4_mapped", None) or address
                if ip in _FAKE_IP and record["host"] != host and port == 443:
                    if mirror and not self.mapped:
                        print("内置镜像使用系统 DNS 合成地址；保留 HTTPS 域名及证书校验。")
                        self.mapped = True
                    if self.mapped:
                        continue
                require(ip.is_global and not ip.is_multicast and not ip.is_reserved, "拒绝非公网地址。")
            return records

    class ObservedResponse(ClientResponse):
        async def json(self, **kwargs):
            # 只观察产品读取的结果，不提前消费正文，不改变取源记账时机。
            result = await super().json(**kwargs)
            if self.url.path == REFER and isinstance(result, dict) and result.get("code") == 200 and isinstance(result.get("url"), str):
                guard.observe_source(self.url.origin().join(URL(result["url"])).with_fragment(None))
            return result

    init = ClientSession.__init__
    original = ClientSession._request

    def create(session, **kwargs):
        connector = CheckedConnector(limit=connections)
        init(session, connector=connector, response_class=ObservedResponse, timeout=ClientTimeout(total=20), **kwargs)

    async def limited(session, method, url, **kwargs):
        # 同时覆盖 request 与 get，保留产品的 Refer 防重放中间件。
        kwargs.update(allow_redirects=False, middlewares=(guard.check, *kwargs.get("middlewares", ())))
        return await original(session, method, url, **kwargs)

    with patch.object(ClientSession, "__init__", create), patch.object(ClientSession, "_request", limited):
        yield


def verify_epub(directory):
    files = [entry for entry in directory.rglob("*") if entry.is_file()]
    require(len(files) == 1 and files[0].suffix.lower() == ".epub", "文件数量或格式异常。")
    path = files[0]
    require(directory in path.resolve().parents and 0 < path.stat().st_size <= MAX_BYTES, "目标或大小越界。")
    with ZipFile(path) as book:
        require(sum(item.file_size for item in book.infolist()) <= 32 * 1024 * 1024, "解压大小异常。")
        require(book.testzip() is None and book.read("mimetype").strip() == b"application/epub+zip", "EPUB 或 ZIP 校验失败。")
        require(book.getinfo("META-INF/container.xml").file_size > 0, "缺少 EPUB 容器。")
    return path.read_bytes()


async def preview_and_run(engine, auth, details, dest, guard):
    from kmdr import engine as api

    guard.stage = "选卷"
    volumes = [v for v in details.volumes if v.id == "2202"]
    require(details.book.id == "51044" and len(volumes) == 1, "未找到唯一的指定卷。")
    volume = volumes[0]
    require(volume.vol_type.name == "EXTRA" and 0 < volume.size <= 0.6, "卷类型或估算越界。")
    selection = api.VolumeSelection(ids=frozenset({volume.id}), limit=1)
    print(f"51044 / EXTRA 2202，单卷估算 {volume.size:g} MB。")
    if guard.download:
        guard.stage = "临时账号池核对"
        pool = await engine.get(api.DefaultAccountManager).list(api.AccountListRequest(num_workers=1))
        require(len(pool.accounts) == 1 and pool.accounts[0].username == auth.view.username and not pool.warnings, "临时池与本次身份不符。")
        normal = auth.view.user_quota
        require(normal and normal.remaining_mb is not None and normal.remaining_mb >= 4 * volume.size, "普通额度无法覆盖四次估算。")
    implementations = (api.ReferViaDownloader, api.DirectDownloader, api.FailoverReferViaDownloader, api.FailoverDirectDownloader)
    contents = []
    for i, implementation in enumerate(implementations):
        if i:
            guard.stage = "策略间隔"
            await asyncio.sleep(3)
        mode = MODES[i]
        guard.stage = f"{mode} 预览"
        folder = dest
        if guard.download:
            folder = dest / str(i)
            folder.mkdir()
        options = api.DownloadOptions(dest=str(folder), format="epub", retry=0, vip=False, disable_multi_part=True)
        downloader = engine.get(implementation)
        count = guard.calls.copy()
        plan = await downloader.plan(auth.account, details, selection, options)
        view = plan.view
        require(guard.calls == count and view.selected == view.pending == (volume,) and not view.skipped, "预览出现请求或选卷、跳过异常。")
        require(view.estimate_mb == volume.size and view.format == "epub" and Path(view.target_path).resolve().parent == folder, "目标或估算不符。")
        require(view.strategy == mode.split()[0] and view.use_pool == (i >= 2), "下载策略不符。")
        print(f"{guard.stage}通过，待下载 1 卷，无网络请求。", flush=True)
        if not guard.download:
            return
        require(view.check.quota_known and not view.check.insufficient and not view.warnings, "预检不通过。")
        guard.stage = f"{mode} 下载"
        guard.start(mode)
        receipt = await downloader.submit(plan)
        require(receipt.batch_id and not receipt.skipped and not receipt.warnings, "提交异常。")
        result = await downloader.wait(receipt.batch_id)
        if result.first_failure:
            print(f"批次首个失败业务码：{result.first_failure.code:d}")
        require(result.state is api.BatchState.SUCCEEDED and result.summary == api.BatchSummary(selected=1, completed=1), "批次未完成。")
        require(not result.warnings and guard.calls[mode, "正文"] == 1, "传输警告或正文次数不符。")
        guard.active = None
        guard.stage = f"{mode} 文件校验"
        payload = verify_epub(folder)
        contents.append(payload)
        guard.results[mode] = f"成功，ZIP、CRC 及 EPUB 容器通过，{len(payload)} 字节"
        print(f"{mode} 完成。", flush=True)
    same = all(data == contents[0] for data in contents)
    print("四份文件字节一致。" if same else "四份文件字节不一致。")
    require(same, "文件一致性检查未通过。")


async def check_engine(dest, guard):
    from kmdr import engine as api

    if Path(api.__file__).resolve() != SRC / "kmdr" / "engine" / "__init__.py":
        raise RuntimeError
    user = os.environ.pop("KMOE_USERNAME", None)
    password = os.environ.pop("KMOE_PASSWORD", None)
    if not user or not password:
        print("未提供完整环境凭证，停止。")
        return False

    try:
        with restricted_http(guard):
            async with api.KmdrEngine(num_workers=1) as engine:
                guard.stage = "登录及在线验证"
                login = engine.get(api.DefaultAuthenticator)
                auth = await login.authenticate(api.AuthRequest(user, password, auto_save=guard.download))
                del user, password
                require(auth.verification is api.Verification.ONLINE and auth.view.quota_known and not auth.warnings, "在线验证或额度解析失败。")
                print("在线验证成功，额度可解析。")

                async def current():
                    return auth

                guard.stage = "认证搜索"
                page = await engine.get(api.DefaultCataloger).catalog(api.CatalogRequest(KEYWORD), current)
                require(page.count > 0, "认证搜索无匹配。")
                print(f"认证搜索：{page.count} 条。")
                guard.stage = "详情"
                details = await engine.get(api.DefaultLister).list(api.ListRequest(BOOK))
                print(f"详情：{len(details.volumes)} 卷。")
                await preview_and_run(engine, auth, details, dest, guard)
                guard.stage = "引擎收尾"
        return True
    except api.BusinessError as exc:
        print(f"{guard.stage}失败，业务码 {exc.code:d}。")
        return False


def isolate(root):
    home, work, dest = (root / name for name in ("home", "work", "dest"))
    for directory in (home, work, dest):
        directory.mkdir()
    os.environ.update(HOME=str(home), USERPROFILE=str(home), KMDR_TEST_DIR=str(dest), XDG_RUNTIME_DIR=str(work))
    os.environ.pop("SSLKEYLOGFILE", None)
    os.chdir(work)
    config = home / ".kmdr"
    if Path.home().resolve() != home or Path.cwd() != work or config.resolve() != config or dest.resolve() != dest:
        raise RuntimeError
    with config.open("xb") as stream:
        stream.write(b"{}")
    sys.path.insert(0, str(SRC))
    print("临时主目录、配置、工作目录和目标已隔离。", flush=True)
    return config, dest


def run(root, guard):
    config, dest = isolate(root)
    try:
        return asyncio.run(asyncio.wait_for(check_engine(dest, guard), timeout=210 if guard.download else 80))
    finally:
        if not guard.download:
            require(config.read_bytes() == b"{}" and not any(dest.iterdir()), "只读环境发生变化。")
            print("临时配置未变，目标为空。")


def main():
    if sys.argv[1:] not in (["--live-readonly"], ["--live-download-4"]):
        print("未显式开启，未联网。")
        return 2
    logging.disable(logging.CRITICAL)
    guard = Guard(sys.argv[1] == "--live-download-4")
    cwd = Path.cwd()
    temp = None
    try:
        with TemporaryDirectory(prefix="kmdr-live-") as temp:
            try:
                passed = run(Path(temp).resolve(), guard)
            finally:
                os.chdir(cwd)
        return 0 if passed else 1
    except PermissionError as exc:
        print("环境权限不足，系统错误码：", getattr(exc, "winerror", None))
    except asyncio.TimeoutError:
        print("到达本轮时限。")
    except Exception:
        print(f"{guard.stage}中止，未输出原始异常。")
    finally:
        guard.report()
        print("临时环境已清理。" if temp and not Path(temp).exists() else "未确认临时环境清理。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
