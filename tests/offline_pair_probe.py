"""Windows/Linux 设施自测：python -B -m tests.offline_pair_probe（无参数，不导入应用）。"""

from tests.offline_pair import _require_entry, _run_pair

if __name__ == "__main__":
    _require_entry()
    _run_pair(probe=True)
    print("固定双角色模拟协议、越界拦截和进程回收通过；未运行引擎")
