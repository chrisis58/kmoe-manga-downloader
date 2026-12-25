"""默认只认可本次工作树的源码；安装产物检查必须显式加载专用插件。"""

from pathlib import Path


def expected_root(pytestconfig) -> Path:
    plugin = pytestconfig.pluginmanager.getplugin("tests.packaging.installed")
    if plugin is None:
        return Path(__file__).resolve().parents[2] / "src"
    return plugin.SITE_PACKAGES
