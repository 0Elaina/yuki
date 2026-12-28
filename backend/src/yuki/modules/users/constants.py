from enum import StrEnum
from http import HTTPStatus

from yuki.common.codes import ApiCode

USERNAME_MIN_LENGTH = 3
USERNAME_MAX_LENGTH = 32
DISPLAY_NAME_MAX_LENGTH = 64
EMAIL_MAX_LENGTH = 254
AVATAR_URL_MAX_LENGTH = 512

# 用户名仅允许英文字母、数字与常见半角符号(不含空白)
USERNAME_PATTERN = r"^[A-Za-z0-9_.\-@+]+$"


class UserStatus(StrEnum):
    """用户账号状态"""

    ACTIVE = "active"
    DISABLED = "disabled"


class UserApiCode:
    """用户模块业务码"""

    USER_NOT_FOUND = ApiCode(HTTPStatus.NOT_FOUND, "USER_NOT_FOUND", "用户不存在")
