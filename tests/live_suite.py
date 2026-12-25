"""仅在单独获准后用 python -B -I -X utf8 tests/live_suite.py --live-suite 运行十项真实下载。"""

import asyncio
import io
import logging
import os
import re
import sys
import unittest
from collections import Counter
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

# 后缀、书号、卷数、单卷估算上限（MB）。既限制原用例，也防止新增用例自动获得联网许可。
CASES = {
    "multiple_volumes": ("51044", 3, 0.6),
    "multiple_volumes_mirror": ("51044", 1, 0.6),
    "multiple_volumes_with_multiple_workers": ("51044", 3, 0.6),
    "single_volume_use_vip": ("51044", 1, 0.6),
    "single_volumes_mobile": ("51044", 1, 0.6),
    "volume_with_callback": ("51044", 1, 0.4),
    "volume_with_direct_downloader": ("51043", 1, 0.4),
    "volume_with_direct_downloader_and_use_vip": ("51043", 1, 0.4),
    "volume_with_direct_downloader_disable_multi_part": ("51043", 1, 0.4),
    "volume_with_refer_via_downloader_disable_multi_part": ("51043", 1, 0.4),
}
PREFIX = "test_download_"


class SuiteGuard:
    """只放行本例公开计划中的卷。分片探测与单流回退只可沿用第一次的来源。"""

    def __init__(self, live, dest):
        self.live = live
        self.dest = dest
        self.totals = Counter()
        self.results = dict.fromkeys(CASES, "未测")
        self.begin("")

    def begin(self, case):
        self.case = case
        self.book, self.count, self.cap = CASES.get(case, (None, 0, 0))
        # 站点估算按一位小数显示。三卷用例的原始文件断言针对合计，不是逐卷。
        self.max_bytes = 1024 * 1024 if self.count == 3 else self.live.MAX_BYTES
        self.direct = "direct_downloader" in case
        self.mobi = case.endswith("mirror")
        self.volumes = set()
        self.calls = Counter()
        self.sources = {}
        self.requesters = {}
        self.redirects = {}
        self.code = None
        self.step = "命令"
        self.output = io.StringIO()

    def ensure(self, ok, reason):
        if not ok:
            self.step = reason
            raise RuntimeError

    def allow(self, key, limit=1):
        self.ensure(self.calls[key] < limit, "请求次数越界")
        self.calls[key] += 1

    def plan(self, view):
        self.allow("提交")
        self.ensure(view.book.id == self.book and view.strategy == ("direct" if self.direct else "refer") and not view.use_pool, "计划身份")
        self.ensure(view.format == ("mobi" if self.mobi else "epub") and not view.skipped and not view.warnings, "计划格式或预警")
        self.ensure(Path(view.target_path).resolve().parent == self.dest / (PREFIX + self.case), "目标越界")
        self.ensure(view.selected == view.pending and len(view.pending) == self.count, "计划卷数")
        self.ensure(all(v.vol_type.name == "EXTRA" and 0 < v.size <= self.cap for v in view.pending), "卷类型或估算越界")
        volumes = {v.id for v in view.pending}
        self.ensure(len(volumes) == self.count and all(re.fullmatch(r"[A-Za-z0-9_-]{1,32}", v) for v in volumes), "卷标识")
        self.ensure(self.totals["计划"] + self.count <= 14, "总卷数越界")
        self.totals["计划"] += self.count
        self.volumes = volumes

    def observe_source(self, url):
        # 同时有多个卷读 JSON，按实际读响应的协程关联卷，分片协程只复用该来源。
        volume = self.requesters.pop(asyncio.current_task())
        self.ensure(url not in self.sources, "来源重复")
        self.sources[url] = volume

    def _file(self, request, volume, *, direct=False):
        self.step = "文件请求"
        span = request.headers.get("Range")
        if not span:
            phase = "单流"
        elif span == "bytes=0-0":
            phase = "探测"
        else:
            match = re.fullmatch(r"bytes=0-([0-9]+)", span)
            self.ensure(match and int(match[1]) < self.max_bytes and self.calls[volume, "探测"], "分片范围越界")
            phase = "分片"
        self.ensure(not self.case.endswith("disable_multi_part") or phase == "单流", "意外分片")
        self.allow((volume, phase))
        if direct:
            self.totals["Direct 请求"] += 1
        return volume, str(request.url.origin()) if direct else None, phase

    def authorize(self, request):
        url = request.url
        origin = str(url.origin())
        site = origin in self.live.MIRRORS
        cookie = bool(request.headers.get("Cookie"))
        self.ensure(url.scheme == "https" and url.user is None and request.ssl is True and request.proxy is None, "连接越界")
        self.ensure(not any(h in request.headers for h in ("Authorization", "Proxy-Authorization")), "额外认证头")
        task = asyncio.current_task()
        if task in self.redirects or url in self.sources:
            self.ensure(request.method == "GET", "文件请求方式")
            self.ensure(not site or not url.path.lower().startswith(("/dl/", self.live.REFER, "/login", "/my.php")), "跳转越界")
            if task in self.redirects:
                expected, transfer = self.redirects.pop(task)
                self.ensure(url == expected and (not cookie or origin == transfer[1]), "跳转地址或身份越界")
                return transfer
            self.ensure(not cookie, "匿名来源带凭证")
            return self._file(request, self.sources[url])

        self.ensure(site, "镜像越界")
        key = request.method, url.path
        if key == ("HEAD", "/login.php") and not cookie:
            self.step = "选站"
            self.allow((origin, "选站"), 2 + self.count if self.case else 1)
        elif key == self.live.LOGIN and not self.case:
            self.step = "登录"
            self.allow("登录")
            self.totals["登录"] += 1
        elif key == ("GET", "/my.php") and cookie:
            self.step = "认证"
            self.allow("认证")
        elif self.case and request.method == "GET" and url.path in (f"/c/{self.book}.htm", "/data_book.php"):
            self.step = "详情"
            self.allow(url.path)
        else:
            self.step = "取源"
            self.ensure(self.volumes and request.method == "GET" and cookie, "未授权请求")
            formats = "1" if self.mobi else "2"
            vip = {"0", "1"} if self.case.endswith("use_vip") else {"0"}
            if self.direct:
                match = re.fullmatch(r"/dl/([0-9]+)/([A-Za-z0-9_-]+)/1/([12])/([01])/", url.path)
                self.ensure(match and not url.query and match[1] == self.book and match[2] in self.volumes, "Direct 目标")
                self.ensure(match[3] == formats and match[4] in vip, "Direct 参数")
                return self._file(request, match[2], direct=True)
            query = url.query
            self.ensure(url.path == self.live.REFER and len(query) == 5 and query["b"] == self.book and query["v"] in self.volumes, "Refer 目标")
            self.ensure(query["json"] == "1" and query["vip"] in vip and query["mobi"] == formats, "Refer 参数")
            self.allow((query["v"], "取源"))
            self.requesters[task] = query["v"]
            self.totals["Refer"] += 1
        return None

    async def check(self, request, handler):
        from yarl import URL

        self.allow("请求", 80)
        transfer = self.authorize(request)
        response = await handler(request)
        try:
            self.ensure(response.status not in (401, 403, 429), "认证或访问受限")
            if transfer:
                volume, origin, phase = transfer
                if response.status in (301, 302, 303, 307, 308):
                    self.allow((volume, phase, "跳转"), 6)
                    target = request.url.join(URL(response.headers["Location"])).with_fragment(None)
                    if str(target.origin()) != origin:
                        origin = None
                    self.redirects[asyncio.current_task()] = target, (volume, origin, phase)
                elif response.status in (200, 206):
                    size = response.content_length
                    self.ensure(size is not None and 0 < size <= self.max_bytes, "正文大小越界或未知")
                    if phase == "探测":
                        self.totals["探测"] += 1
                    elif phase == "单流" or response.status == 206:
                        self.allow((volume, "正文"))
                        self.calls["大小"] += size
                        self.ensure(self.count != 3 or self.calls["大小"] < 3 * 0.6 * 1024 * 1024, "三卷合计大小越界")
                        self.totals["字节"] += size
                        self.totals["正文"] += 1
            return response
        except BaseException:
            response.close()
            raise

    def validate_frame(self):
        frame = self.output.getvalue()
        hide, show = "\x1b[?25l", "\x1b[?25h"
        self.ensure(frame.count(hide) == frame.count(show) > 0 and frame.rfind(hide) < frame.rfind(show), "光标恢复")
        text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", frame)
        self.ensure("进度展示已停止" not in text, "展示降级")
        expected = f"批次已完成：选中 {self.count}，完成 {self.count}，跳过 0，失败 0，取消 0"
        self.ensure(text.rstrip().endswith(expected), "末帧汇总")
        # 只报告计数，不保存或输出带有站点内容的原始终端帧。
        last_rows = text.rstrip().splitlines()[-self.count - 1 : -1]
        self.totals["完成行"] += sum("完成" in row and "100.0%" in row and "[" in row and "," in row and "]" in row for row in last_rows)
        self.totals["彩色批次"] += int("\x1b[34m" in frame and "\x1b[32m完成" in frame)
        self.ensure(sum(self.calls[v, "正文"] for v in self.volumes) == self.count, "正文次数")


class Result(unittest.TestResult):
    """不渲染异常、回溯或断言的实际值；安全检查或认证异常时停止。"""

    def __init__(self, guard):
        super().__init__()
        self.guard = guard

    def startTest(self, test):
        self.guard.begin(test._testMethodName.removeprefix(PREFIX))
        super().startTest(test)

    def addSuccess(self, test):
        self.guard.results[self.guard.case] = "通过（末帧、光标、无降级）"

    def addError(self, test, err):
        case = self.guard.case or "登录准备"
        code = f"，退出码 {self.guard.code:d}" if self.guard.code else ""
        self.guard.results[case] = f"失败（{self.guard.step}{code}）"
        if self.guard.step not in {"文件断言", "光标恢复", "展示降级", "末帧汇总"}:
            self.stop()

    addFailure = addError


def run_suite(guard):
    from rich.console import Console

    from kmdr import engine as api
    from kmdr.frontend.terminal import cli, commands
    from tests import test_kmdr_download as cases

    os.environ.pop("KMOE_USERNAME", None)
    os.environ.pop("KMOE_PASSWORD", None)
    guard.ensure(Path(api.__file__).resolve() == guard.live.SRC / "kmdr" / "engine" / "__init__.py", "源码位置")
    guard.ensure(Path(cases.BASE_DIR).resolve() == guard.dest, "临时目录")
    guard.ensure(cases.KMOE_USERNAME and cases.KMOE_PASSWORD, "凭证缺失")
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(cases.TestKmdrDownload)
    guard.ensure({t._testMethodName for t in suite} == {PREFIX + key for key in CASES} and suite.countTestCases() == 10, "测试清单")
    original_confirm = commands.confirm_download
    original_submit = api.ReferViaDownloader.submit

    def console(**kwargs):
        return Console(
            file=guard.output, force_terminal=True, force_interactive=True, force_jupyter=False, legacy_windows=False, width=100, log_path=False
        )

    def confirm(check, *args, **kwargs):
        guard.ensure(check.quota_known and not check.insufficient, "额度预检")
        return original_confirm(check, *args, **kwargs)

    async def submit(downloader, plan):
        guard.plan(plan.view)
        return await original_submit(downloader, plan)

    def execute(argv):
        guard.code = cli.execute(argv)
        if argv[0] == "login":
            cases.KMOE_USERNAME = cases.KMOE_PASSWORD = None
            guard.output.close()
        if not guard.code and argv[0] == "download":
            guard.validate_frame()
            guard.step = "文件断言"
        return guard.code

    result = Result(guard)
    with ExitStack() as stack:
        stack.enter_context(patch.object(cli, "Console", console))
        stack.enter_context(patch.object(cases, "execute", execute))
        stack.enter_context(patch.object(commands, "confirm_download", confirm))
        for cls in (api.ReferViaDownloader, api.DirectDownloader):
            stack.enter_context(patch.object(cls, "submit", submit))
        stack.enter_context(guard.live.restricted_http(guard, connections=3))
        try:
            suite.run(result)
        finally:
            cases.KMOE_USERNAME = cases.KMOE_PASSWORD = None
    return (
        not result.shouldStop
        and result.testsRun == 10
        and not result.skipped
        and guard.totals["正文"] == 14
        and all(value.startswith("通过") for value in guard.results.values())
    )


def main():
    if sys.argv[1:] != ["--live-suite"] or not __debug__:
        print("未显式开启或断言已禁用，未联网。")
        return 2
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tests import live_readonly as live

    logging.disable(logging.CRITICAL)
    temp = guard = None
    cwd = Path.cwd()
    try:
        with TemporaryDirectory(prefix="kmdr-suite-") as temp:
            try:
                _, dest = live.isolate(Path(temp).resolve())
                os.environ.update(TERM="xterm-256color", KMDR_TEST_DOWNLOAD_GAP_SECONDS="3")
                guard = SuiteGuard(live, dest)
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), patch.object(sys, "stdin", io.StringIO()):
                    success = run_suite(guard)
            finally:
                os.chdir(cwd)
        return 0 if success else 1
    except (Exception, SystemExit, KeyboardInterrupt):
        print(f"启动或收尾失败（{guard.step if guard else '环境隔离'}）；已抑制原始异常。")
        return 1
    finally:
        if guard:
            for case, status in guard.results.items():
                print(f"{case}：{status}")
            keys = ("登录", "计划", "Refer", "Direct 请求", "探测", "正文", "字节", "完成行", "彩色批次")
            print("；".join(f"{key} {guard.totals[key]}" for key in keys))
        print("临时环境已清理。" if temp and not Path(temp).exists() else "未确认临时环境清理。")


if __name__ == "__main__":
    sys.exit(main())
