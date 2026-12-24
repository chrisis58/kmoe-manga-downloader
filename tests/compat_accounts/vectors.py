"""人工固定的 ASCII JSON 原始字节；不接受路径或外部数据，不随测试自动更新。"""

import json

_LOGIN = rb"""{
    "option": {
        "dest": "C:/\u79bb\u7ebf\u4e0b\u8f7d/\u6837\u672c\u4e66",
        "retry": 2
    },
    "cookie": {
        "test-token": "fixture-updated"
    },
"""
_MIRROR = _LOGIN + b'    "base_url": "https://mock.kmdr.invalid",\n'
_UNNAMED = b'    "username": null\n}'
_POOL = rb"""    "username": "fixture-user",
    "cred_pool": [
        {
            "username": "fixture-user",
            "cookies": {
                "test-token": "fixture-updated"
            },
            "level": 4,
            "order": 2,
            "status": "active",
            "note": "\u6d4b\u8bd5\u5907\u6ce8",
            "user_quota": {
                "reset_day": 7,
                "total": 80,
                "used": 8,
                "unsynced_usage": 0.0,
                "update_at": 1767225600.0
            },
            "nickname": "fixture-reader",
            "vip_quota": null,
            "quota_known": true
        }
    ]
}"""

VECTORS = {"cookie-only": _LOGIN + _UNNAMED, "mirror": _MIRROR + _UNNAMED, "pool": _MIRROR + _POOL}

# 单独的显式确认输出；历史样本仅刷新资料时仍逐字节匹配上面三种形态。
CONFIRMED = VECTORS["pool"][:-2] + b',\n    "_kmdr_confirmed_mirror_origin_v1": "https://mock.kmdr.invalid"\n}'


def old_rewrite(revision):
    """比较旧版实际重写与 2.0 重新加载之间的完整 JSON 内容，不约束旧版字段顺序。"""
    data = json.loads(VECTORS["pool"])
    if revision == "v1.0.0":
        del data["base_url"]
    if revision in ("v1.0.0", "v1.2.5"):
        del data["username"], data["cred_pool"]
    elif revision == "v1.3.0":
        del data["cred_pool"][0]["quota_known"]
    return data
