"""四种下载策略一次分派。只有下载命令才需导入这些实现。"""

from kmdr.engine import DirectDownloader, Downloader, FailoverDirectDownloader, FailoverReferViaDownloader, ReferViaDownloader

from .registry import ComponentRegistry

DOWNLOADER = ComponentRegistry[Downloader]("下载方式")
DOWNLOADER.register(hasvalues={"method": 1, "use_pool": False})(ReferViaDownloader)
DOWNLOADER.register(hasvalues={"method": 2, "use_pool": False})(DirectDownloader)
DOWNLOADER.register(hasvalues={"method": 1, "use_pool": True})(FailoverReferViaDownloader)
DOWNLOADER.register(hasvalues={"method": 2, "use_pool": True})(FailoverDirectDownloader)
