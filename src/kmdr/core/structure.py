"""兼容旧代码的模型导入，不初始化终端、会话或配置。"""

from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType

__all__ = ("BookInfo", "VolInfo", "VolumeType")
