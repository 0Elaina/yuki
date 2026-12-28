from fastapi import Depends, Query
from fastapi_pagination import Page, Params, pagination_ctx


class PageParams(Params):
    """通用分页查询参数"""

    page: int = Query(1, ge=1, description="页码, 从 1 开始")
    size: int = Query(20, ge=1, le=100, description="每页条数, 默认 20, 上限 100")


class PageData[T](Page[T]):
    """通用分页响应模型"""

    __params_type__ = PageParams


# 在返回 ApiResponse[PageData[T]] 的路由上通过 dependencies=[PageContext] 启用分页上下文
PageContext = Depends(pagination_ctx(PageData))
