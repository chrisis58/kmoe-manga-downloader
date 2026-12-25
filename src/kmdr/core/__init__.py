"""只保留 1.x 书卷模型的导入路径。"""

from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType

__all__ = ("BookInfo", "VolInfo", "VolumeType")
