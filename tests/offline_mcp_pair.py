"""带 MCP extra 的 Windows/Linux 独占专项：python -B -m tests.offline_mcp_pair。"""

import sys

from tests.offline_pair import WORKER, PairError, _require_entry, _run_pair, _send

REPLIES = {
    "serve": "started",
    "busy": "busy",
    "close": "closing",
    "release": "released",
    "reopen": "reopened",
    "restart": "verified",
    "stop": "stopped",
}


def scenario(service, cli, deadline):
    def step(peer, command):
        _send(peer.process.stdin, command)
        peer.expect(REPLIES[command], deadline)

    step(service, "serve")
    step(cli, "busy")
    step(service, "close")
    step(cli, "busy")
    step(service, "release")
    step(cli, "reopen")
    if service.process.poll() is not None:
        raise PairError("不能用原服务进程退出代替正常释放")
    step(service, "restart")
    for peer in (service, cli):
        step(peer, "stop")


def main():
    _require_entry()
    if not (3, 11) <= sys.version_info[:2] < (3, 15) or not (WORKER.parent / "mcp" / "check_pair.py").is_file():
        raise SystemExit("需要 Python 3.11 至 3.14、MCP extra 和固定双进程节点")
    _run_pair(mcp=True)
    print("MCP 运行及收尾阶段的跨进程配置独占、帮助、正常释放与重启验证通过")


if __name__ == "__main__":
    main()
