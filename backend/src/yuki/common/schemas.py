from pydantic import BaseModel, ConfigDict


class BaseSchema(BaseModel):
    """通用响应 DTO 基类(启用 ORM 属性直接映射)"""

    model_config = ConfigDict(from_attributes=True)
