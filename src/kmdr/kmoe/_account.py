"""账号页面的远端资料，不包含本地用量、存储或结算。"""

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Optional

from bs4 import BeautifulSoup

from .errors import ResponseParseError


@dataclass(frozen=True)
class RemoteAllowance:
    """站点报告的每月额度及已用量（MB）。"""

    reset_day: int
    total: float
    used: float


@dataclass(frozen=True)
class AccountProfile:
    """调用方可用的新 Cookie 和远端快照；缺失额度不是零。"""

    nickname: Optional[str]
    level: int
    is_vip: bool
    ordinary: Optional[RemoteAllowance]
    vip: Optional[RemoteAllowance]
    cookies: Mapping[str, str] = field(repr=False)
    diagnostic: Optional[str] = None


_PROFILE_VARIABLE = re.compile(r"\bvar\s+(is_vip|user_level)\s*=\s*['\"]?([0-9]+)['\"]?\s*(?:;|$)")
_ORDINARY = (r"Lv\d+\s*額度", r"Lv\d+\s*每月額度", r"本月已用免費額度")
_VIP = (r"VIP\s*額度", r"VIP\s*每月額度", r"本月已經用VIP額度")


def _allowance(text: str, labels: tuple[str, str, str]) -> Optional[RemoteAllowance]:
    reset, total, used = labels
    day = re.search(rf"{reset}\s*:\s*每月\s*([0-9]+)\s*日", text)
    total_match = re.search(rf"{total}\s*:\s*([0-9.]+)\s*M", text)
    used_match = re.search(rf"{used}\s*:\s*([0-9.]+)\s*M", text)
    if total_match is not None and used_match is not None:
        try:
            amounts = float(total_match[1]), float(used_match[1])
        except ValueError:
            return None
        if all(map(math.isfinite, amounts)):
            return RemoteAllowance(int(day[1]) if day else 1, *amounts)
    return None


def parse_account(html: str, cookies: dict[str, str]) -> AccountProfile:
    page = BeautifulSoup(html, "html.parser")
    variables = dict(match for script in page.find_all("script") for match in _PROFILE_VARIABLE.findall(script.string or ""))
    nickname = page.select_one("tr#div_nickname_display td:nth-of-type(2)")
    vip = page.select_one("div#div_user_vip")
    if not variables and nickname is None and page.select_one("#div_user_vip, #div_user_nor, #div_user_lv1") is None:
        raise ResponseParseError("PROFILE_RESPONSE_INVALID", "无法识别账号资料页。")
    is_vip = int(variables.get("is_vip", 0)) > 0 or (vip is not None and not re.search(r"display\s*:\s*none\b", vip.get("style", ""), re.I))
    text = page.get_text(separator=" ", strip=True)
    ordinary = _allowance(text, _ORDINARY)
    vip_allowance = _allowance(text, _VIP) if is_vip else None
    diagnostic = None
    if ordinary is None and not re.search(rf"{_ORDINARY[1]}\s*:\s*[0-9.]+\s*M", text):
        diagnostic = "PROFILE_USER_TOTAL_MISSING"
    elif ordinary is None or (is_vip and vip_allowance is None):
        diagnostic = "PROFILE_QUOTA_INCOMPLETE"
    return AccountProfile(
        (nickname.get_text(strip=True).replace("\xa0", "") or None) if nickname else None,
        int(variables.get("user_level", 0)),
        is_vip,
        ordinary,
        vip_allowance,
        MappingProxyType(cookies),
        diagnostic,
    )
