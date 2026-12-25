import os
import time
import unittest
import warnings
from argparse import Namespace

from kmdr.frontend.terminal.cli import execute

BASE_DIR = os.environ.get("KMDR_TEST_DIR", "./tests")
KMOE_USERNAME = os.environ.get("KMOE_USERNAME")
KMOE_PASSWORD = os.environ.get("KMOE_PASSWORD")

TEST_DOWNLOAD_GAP_SECONDS = int(os.environ.get("KMDR_TEST_DOWNLOAD_GAP_SECONDS", 3))

DEFAULT_BASE_URL = "https://kxx.moe"
ALTERNATIVE_BASE_URL = "https://mox.moe"


def kmdr_main(args):
    argv = [args.command]
    for key, value in vars(args).items():
        if key == "command" or value is False:
            continue
        option = "--" + key.replace("_", "-")
        argv.append(option if value is True else f"{option}={value}")
    code = execute(argv)
    if code:
        raise AssertionError(f"命令退出码 {code}")


@unittest.skipUnless(
    KMOE_USERNAME and KMOE_PASSWORD,
    "KMOE_USERNAME and KMOE_PASSWORD must be set in environment variables",
)
class TestKmdrDownload(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        kmdr_main(
            Namespace(
                command="login",
                username=KMOE_USERNAME,
                password=KMOE_PASSWORD,
            )
        )

        if not os.path.exists(BASE_DIR):
            os.makedirs(BASE_DIR, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        from shutil import rmtree

        test_methods = [method for method in dir(cls) if method.startswith("test_")]

        for method in test_methods:
            dir_path = f"{BASE_DIR}/{method}"

            if os.path.exists(dir_path):
                rmtree(dir_path)

    def tearDown(self):
        # avoiding rate limit
        print("Waiting", end="")
        for _ in range(TEST_DOWNLOAD_GAP_SECONDS):
            print(".", end="", flush=True)
            time.sleep(1)
        print()

    def test_download_multiple_volumes(self):
        dest = f"{BASE_DIR}/{self.test_download_multiple_volumes.__name__}"

        kmdr_main(
            Namespace(
                command="download",
                dest=dest,
                book_url=f"{DEFAULT_BASE_URL}/c/51044.htm",
                vol_type="extra",
                volume="all",
                max_size=0.6,
                limit=3,
                retry=0,
            )
        )

        assert len(sub_dir := os.listdir(dest)) == 1, "Expected one subdirectory in the destination"
        assert os.path.isdir(os.path.join(dest, book_dir := sub_dir[0])), "Expected the subdirectory to be a directory"
        assert len(os.listdir(os.path.join(dest, book_dir))) == 3, "Expected 3 volumes to be downloaded"

        total_size = sum(
            os.path.getsize(os.path.join(dest, book_dir, f))
            for f in os.listdir(os.path.join(dest, book_dir))
            if os.path.isfile(os.path.join(dest, book_dir, f))
        )
        assert total_size < 3 * 0.6 * 1024 * 1024, "Total size of downloaded files exceeds 0.6 MB"

    def test_download_multiple_volumes_mirror(self):
        dest = f"{BASE_DIR}/{self.test_download_multiple_volumes_mirror.__name__}"

        kmdr_main(
            Namespace(
                command="download",
                dest=dest,
                ##################### WARNING #####################
                # 这个 URL 可能会在未来失效，因为 MOX 站点不保证长期可用
                # 这里使用 MOX 站点是为了测试多源下载功能
                # 如果确认是镜像站失效，请替换为其他可用的镜像站
                book_url=f"{ALTERNATIVE_BASE_URL}/c/51044.htm",
                vol_type="extra",
                volume="all",
                max_size=0.6,
                format="mobi",
                limit=1,
                retry=0,
            )
        )

        assert len(sub_dir := os.listdir(dest)) == 1, "Expected one subdirectory in the destination"
        assert os.path.isdir(os.path.join(dest, book_dir := sub_dir[0])), "Expected the subdirectory to be a directory"
        assert len(os.listdir(os.path.join(dest, book_dir))) == 1, "Expected 1 volume to be downloaded"
        assert any(f.endswith(".mobi") for f in os.listdir(os.path.join(dest, book_dir))), "Expected downloaded file to be in mobi format"

        total_size = sum(
            os.path.getsize(os.path.join(dest, book_dir, f))
            for f in os.listdir(os.path.join(dest, book_dir))
            if os.path.isfile(os.path.join(dest, book_dir, f))
        )
        assert total_size < 1 * 0.6 * 1024 * 1024, "Total size of downloaded files exceeds 0.6 MB"

    def test_download_single_volumes_mobile(self):
        dest = f"{BASE_DIR}/{self.test_download_single_volumes_mobile.__name__}"

        kmdr_main(
            Namespace(
                command="download",
                dest=dest,
                book_url=f"{DEFAULT_BASE_URL}/m/c/51044.htm",
                vol_type="extra",
                volume="all",
                max_size=0.6,
                limit=1,
                retry=0,
            )
        )

        assert len(sub_dir := os.listdir(dest)) == 1, "Expected one subdirectory in the destination"
        assert os.path.isdir(os.path.join(dest, book_dir := sub_dir[0])), "Expected the subdirectory to be a directory"
        assert len(os.listdir(os.path.join(dest, book_dir))) == 1, "Expected 1 volume to be downloaded"

        total_size = sum(
            os.path.getsize(os.path.join(dest, book_dir, f))
            for f in os.listdir(os.path.join(dest, book_dir))
            if os.path.isfile(os.path.join(dest, book_dir, f))
        )
        assert total_size < 1 * 0.6 * 1024 * 1024, "Total size of downloaded files exceeds 0.6 MB"

    def test_download_single_volume_use_vip(self):
        dest = f"{BASE_DIR}/{self.test_download_single_volume_use_vip.__name__}"

        kmdr_main(
            Namespace(
                command="download",
                dest=dest,
                book_url=f"{DEFAULT_BASE_URL}/c/51044.htm",
                vol_type="extra",
                volume="all",
                max_size=0.6,
                limit=1,
                retry=0,
                vip=True,
            )
        )

        assert len(sub_dir := os.listdir(dest)) == 1, "Expected one subdirectory in the destination"
        assert os.path.isdir(os.path.join(dest, book_dir := sub_dir[0])), "Expected the subdirectory to be a directory"
        assert len(os.listdir(os.path.join(dest, book_dir))) == 1, "Expected 1 volume to be downloaded"

        total_size = sum(
            os.path.getsize(os.path.join(dest, book_dir, f))
            for f in os.listdir(os.path.join(dest, book_dir))
            if os.path.isfile(os.path.join(dest, book_dir, f))
        )
        assert total_size < 1 * 0.6 * 1024 * 1024, "Total size of downloaded files exceeds 0.6 MB"

    def test_download_volume_with_direct_downloader_and_use_vip(self):
        dest = f"{BASE_DIR}/{self.test_download_volume_with_direct_downloader_and_use_vip.__name__}"

        kmdr_main(
            Namespace(
                command="download",
                dest=dest,
                book_url=f"{DEFAULT_BASE_URL}/c/51043.htm",
                vol_type="extra",
                volume="all",
                max_size=0.4,
                method=2,  # use direct download method
                limit=1,
                retry=0,
                num_workers=1,
                vip=True,
            )
        )

        assert len(sub_dir := os.listdir(dest)) == 1, "Expected one subdirectory in the destination"
        assert os.path.isdir(os.path.join(dest, book_dir := sub_dir[0])), "Expected the subdirectory to be a directory"
        assert len(os.listdir(os.path.join(dest, book_dir))) == 1, "Expected 1 volume to be downloaded"

    def test_download_multiple_volumes_with_multiple_workers(self):
        dest = f"{BASE_DIR}/{self.test_download_multiple_volumes_with_multiple_workers.__name__}"

        kmdr_main(
            Namespace(
                command="download",
                dest=dest,
                book_url=f"{DEFAULT_BASE_URL}/c/51044.htm",
                vol_type="extra",
                volume="all",
                max_size=0.6,
                limit=3,
                retry=0,
                num_workers=3,
            )
        )

        assert len(sub_dir := os.listdir(dest)) == 1, "Expected one subdirectory in the destination"
        assert os.path.isdir(os.path.join(dest, book_dir := sub_dir[0])), "Expected the subdirectory to be a directory"
        assert len(os.listdir(os.path.join(dest, book_dir))) == 3, "Expected 3 volumes to be downloaded"

        total_size = sum(
            os.path.getsize(os.path.join(dest, book_dir, f))
            for f in os.listdir(os.path.join(dest, book_dir))
            if os.path.isfile(os.path.join(dest, book_dir, f))
        )
        assert total_size < 3 * 0.6 * 1024 * 1024, "Total size of downloaded files exceeds 0.6 MB"

    def test_download_volume_with_callback(self):
        # 回调固定为本地标记；站点文本和临时路径都不进入 shell 模板。
        dest = os.path.abspath(os.path.join(BASE_DIR, self.test_download_volume_with_callback.__name__))
        os.makedirs(dest, exist_ok=True)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(dest)

        kmdr_main(
            Namespace(
                command="download",
                dest=dest,
                book_url=f"{DEFAULT_BASE_URL}/c/51044.htm",
                vol_type="extra",
                volume="all",
                max_size=0.4,
                limit=1,
                retry=0,
                callback="echo KMDR_CALLBACK_OK > callback.log",
            )
        )

        assert len(files := os.listdir(dest)) == 2, "Expected one subdirectory and one callback log file in the destination"
        assert "callback.log" in files, "Expected callback log file to be present"
        with open(os.path.join(dest, "callback.log")) as f:
            log_content = f.read()
            assert log_content.strip() == "KMDR_CALLBACK_OK", "回调标记与预期不符"
        files.remove("callback.log")
        assert os.path.isdir(os.path.join(dest, book_dir := files[0])), "Expected the subdirectory to be a directory"
        assert len(os.listdir(os.path.join(dest, book_dir))) == 1, "Expected 1 volume to be downloaded"

    def test_download_volume_with_direct_downloader(self):
        dest = f"{BASE_DIR}/{self.test_download_volume_with_direct_downloader.__name__}"

        kmdr_main(
            Namespace(
                command="download",
                dest=dest,
                book_url=f"{DEFAULT_BASE_URL}/c/51043.htm",
                vol_type="extra",
                volume="all",
                max_size=0.4,
                method=2,  # use direct download method
                limit=1,
                retry=0,
                num_workers=1,
            )
        )

        assert len(sub_dir := os.listdir(dest)) == 1, "Expected one subdirectory in the destination"
        assert os.path.isdir(os.path.join(dest, book_dir := sub_dir[0])), "Expected the subdirectory to be a directory"
        assert len(os.listdir(os.path.join(dest, book_dir))) == 1, "Expected 1 volume to be downloaded"

    def test_download_volume_with_refer_via_downloader_disable_multi_part(self):
        dest = f"{BASE_DIR}/{self.test_download_volume_with_refer_via_downloader_disable_multi_part.__name__}"

        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", category=DeprecationWarning, message="本函数可能不会积极维护")
            kmdr_main(
                Namespace(
                    command="download",
                    dest=dest,
                    book_url=f"{DEFAULT_BASE_URL}/c/51043.htm",
                    vol_type="extra",
                    volume="all",
                    max_size=0.4,
                    limit=1,
                    retry=0,
                    num_workers=1,
                    disable_multi_part=True,
                )
            )

        assert len(sub_dir := os.listdir(dest)) == 1, "Expected one subdirectory in the destination"
        assert os.path.isdir(os.path.join(dest, book_dir := sub_dir[0])), "Expected the subdirectory to be a directory"
        assert len(os.listdir(os.path.join(dest, book_dir))) == 1, "Expected 1 volume to be downloaded"

    def test_download_volume_with_direct_downloader_disable_multi_part(self):
        dest = f"{BASE_DIR}/{self.test_download_volume_with_direct_downloader_disable_multi_part.__name__}"

        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", category=DeprecationWarning, message="本函数可能不会积极维护")
            kmdr_main(
                Namespace(
                    command="download",
                    dest=dest,
                    book_url=f"{DEFAULT_BASE_URL}/c/51043.htm",
                    vol_type="extra",
                    volume="all",
                    max_size=0.4,
                    method=2,  # use direct download method
                    limit=1,
                    retry=0,
                    num_workers=1,
                    disable_multi_part=True,
                )
            )

        assert len(sub_dir := os.listdir(dest)) == 1, "Expected one subdirectory in the destination"
        assert os.path.isdir(os.path.join(dest, book_dir := sub_dir[0])), "Expected the subdirectory to be a directory"
        assert len(os.listdir(os.path.join(dest, book_dir))) == 1, "Expected 1 volume to be downloaded"
