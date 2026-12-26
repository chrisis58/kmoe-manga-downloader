"""个人 MCP 客户端示例。只连接本机回环服务，默认只预览，不在参数或代码中保存令牌。"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import sys
import warnings

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


class ToolFailure(Exception):
    """工具调用失败，与查询到已失败的批次不同。"""


def show(label: str, value: object) -> None:
    # 站点文字是不可信数据。按 JSON 展示，不把卷名、简介等解释为命令或确认指令。
    print(label, json.dumps(value, ensure_ascii=False, indent=2))


async def call(client: Client, name: str, **arguments) -> dict:
    reply = await client.call_tool(name, arguments)
    payload = reply.structured_content
    if payload["warnings"]:
        show("警告：", payload["warnings"])
    if reply.is_error:
        error = payload["error"]
        show("工具调用失败：", error)
        if error["code"] == 49:
            print("记录未知、已淘汰或服务已重启。请核对原记录，不要重复提交。")
        raise ToolFailure(error["code"])
    return payload["data"]


async def browse(client: Client) -> None:
    url = await asyncio.to_thread(input, "可信书籍链接：")
    details = await call(client, "get_book_details", book_url=url)
    show("书籍与卷概况（全书标称大小不是待下载量）：", details)
    keyword = await asyncio.to_thread(input, "卷名关键词（回车浏览全部）：")
    query = {"keyword": keyword} if keyword else {}
    page = 1
    while True:
        hits = await call(client, "search_volumes", book_url=url, page=page, page_size=20, **query)
        show("本页结果（连载索引仅为起始话数）：", hits)
        if not hits["volumes"]:
            return
        choice = await asyncio.to_thread(input, "输入本页卷 ID 预览，回车翻页，末页回车结束：")
        if choice:
            volume = next((row for row in hits["volumes"] if row["id"] == choice), None)
            if volume is None:
                print("本页没有该卷 ID，未提交。")
                return
            break
        if page * hits["page_size"] >= hits["total"]:
            return
        page += 1

    selection = {"book_url": url, "volume_ids": [volume["id"]]}
    plan = await call(client, "plan_download", **selection)
    show("本机服务的预览（只用当前账号；请核对卷、相对目录、待下载量、全部选卷额度及警告）：", plan)
    if plan["selected"] != [volume]:
        print("卷资料已变化，请重新核对，未提交。")
        return
    if await asyncio.to_thread(input, "提交会重新规划并可能消耗额度。仅输入“确认提交”才执行：") != "确认提交":
        print("预览结束，未提交。")
        return
    receipt = await call(client, "submit_download", **selection)
    show("接收回执（不代表下载成功）：", receipt)
    if receipt["batch_id"] is not None:
        print("用 --batch 和回执中的原始 batch_id 另行查询；重复跳过项需跟进 original_batch_id。")


async def inspect_batch(client: Client, batch_id: str, *, cancel: bool) -> None:
    batch = await call(client, "get_progress", batch_id=batch_id)
    show("批次快照：", batch)
    if cancel and batch["state"] in {"queued", "running"}:
        if await asyncio.to_thread(input, "输入“确认取消”才停止上述整个批次的未完成工作：") != "确认取消":
            return
        batch = await call(client, "cancel_batch", batch_id=batch_id)
        show("取消请求结果：", batch)
    if batch["state"] == "failed":
        show("查询成功，但批次执行失败；不要自动重提。首因：", batch["result"]["first_failure"])
    elif batch["result"] is None:
        print("尚未结束，stopping 也不代表已取消。稍后用原批次标识继续查询。")


async def run(token: str, *, port: int = 8000, batch: str | None = None, cancel: bool = False) -> int:
    url = f"http://127.0.0.1:{port}/mcp"
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, trust_env=False, follow_redirects=False) as http:
        async with Client(streamable_http_client(url, http_client=http)) as client:
            try:
                if batch is None:
                    await browse(client)
                else:
                    await inspect_batch(client, batch, cancel=cancel)
            except ToolFailure as failure:
                return failure.args[0]
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000, help="已核对的本机服务端口，默认 8000")
    parser.add_argument("--batch", help="按回执原始批次标识查询，不重新提交")
    parser.add_argument("--cancel", action="store_true", help="查询后询问是否整批取消，须与 --batch 同用")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口必须为 1 至 65535 之间的整数")
    if args.cancel and not args.batch:
        parser.error("取消前必须提供 --batch")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("请在本机交互终端运行示例。", file=sys.stderr)
        return 2
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            token = getpass.getpass("本机 MCP 服务令牌（隐藏输入）：")
        return asyncio.run(run(token, **vars(args)))
    except (EOFError, KeyboardInterrupt):
        print("已退出；断开连接不会取消已接收的下载。", file=sys.stderr)
    except Exception:
        # 不打印可能携带请求头或网络参数的底层异常。
        print("请核对本机服务、令牌及协议版本。若提交后断连，不要盲目重提。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
