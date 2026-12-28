from __future__ import annotations

import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated
from urllib.parse import quote

import aioboto3
from aiobotocore.config import AioConfig
from botocore.exceptions import ClientError
from fastapi import Depends, Request

if TYPE_CHECKING:
    from types_aiobotocore_s3.client import S3Client
    from types_aiobotocore_s3.type_defs import CopyObjectRequestTypeDef

    from yuki.core.config import Settings

_S3_BOTO_CONFIG = AioConfig(
    signature_version="s3v4",
    s3={"addressing_style": "path"},
)
_S3_DELETE_BATCH_LIMIT = 1000
_DOWNLOAD_CHUNK_BYTES = 1024 * 1024
_UNSAFE_FILENAME_CHARS = re.compile(r'[\r\n\x00"\\]')


class StorageDeleteError(RuntimeError):
    """对象存储删除失败"""

    def __init__(self, failed_keys: Sequence[str]) -> None:
        self.failed_keys = list(failed_keys)
        super().__init__(f"对象存储删除失败: {', '.join(self.failed_keys)}")


def _build_content_disposition(filename: str) -> str:
    """按 RFC 5987 生成兼容中文与特殊字符的附件下载头"""
    cleaned = _UNSAFE_FILENAME_CHARS.sub("_", filename).strip() or "download"
    ascii_fallback = cleaned.encode("ascii", "ignore").decode("ascii").strip() or "download"
    encoded_utf8 = quote(cleaned, safe="")
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded_utf8}"


@dataclass(frozen=True, slots=True)
class S3ObjectMeta:
    """对象存储元数据校验结果"""

    content_length: int
    content_type: str | None
    etag: str | None


class S3Storage:
    """RustFS(S3 兼容)双端点异步网关: 内网操作与客户端预签名端点分离"""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._session = aioboto3.Session(
            aws_access_key_id=settings.s3_access_key.get_secret_value() or None,
            aws_secret_access_key=settings.s3_secret_key.get_secret_value() or None,
            region_name=settings.s3_region,
        )

    @property
    def public_bucket(self) -> str:
        return self._settings.s3_public_bucket

    @property
    def private_bucket(self) -> str:
        return self._settings.s3_private_bucket

    @asynccontextmanager
    async def _client(self, *, public_endpoint: bool = False) -> AsyncIterator[S3Client]:
        endpoint_url = (
            self._settings.s3_public_endpoint_url
            if public_endpoint
            else self._settings.s3_endpoint_url
        )
        async with self._session.client(
            "s3",
            endpoint_url=endpoint_url,
            config=_S3_BOTO_CONFIG,
        ) as client:
            yield client

    def public_object_url(self, key: str) -> str:
        """拼接公开桶对象的长期稳定访问直链"""
        base = self._settings.s3_public_endpoint_url.rstrip("/")
        clean_key = key.lstrip("/")
        return f"{base}/{self.public_bucket}/{clean_key}"

    async def presign_put(
        self,
        *,
        bucket: str,
        key: str,
        content_type: str,
        content_length: int,
        expires_in: int | None = None,
    ) -> str:
        """使用公网端点签发绑定 Content-Type 与 Content-Length 的 SigV4 预签名上传 URL"""
        if content_length <= 0:
            raise ValueError("content_length 必须大于 0")
        ttl = expires_in if expires_in is not None else self._settings.s3_presign_ttl_seconds
        async with self._client(public_endpoint=True) as client:
            return await client.generate_presigned_url(
                ClientMethod="put_object",
                Params={
                    "Bucket": bucket,
                    "Key": key,
                    "ContentType": content_type,
                    "ContentLength": content_length,
                },
                ExpiresIn=ttl,
            )

    async def presign_get(
        self,
        *,
        bucket: str,
        key: str,
        expires_in: int | None = None,
        download_filename: str | None = None,
    ) -> str:
        """使用公网端点签发 SigV4 预签名下载 URL"""
        ttl = expires_in if expires_in is not None else self._settings.s3_presign_ttl_seconds
        params: dict[str, str] = {"Bucket": bucket, "Key": key}
        if download_filename:
            params["ResponseContentDisposition"] = _build_content_disposition(download_filename)
        async with self._client(public_endpoint=True) as client:
            return await client.generate_presigned_url(
                ClientMethod="get_object",
                Params=params,
                ExpiresIn=ttl,
            )

    async def head_object(self, *, bucket: str, key: str) -> S3ObjectMeta | None:
        """通过内网端点校验对象是否存在并返回元数据"""
        async with self._client() as client:
            try:
                resp = await client.head_object(Bucket=bucket, Key=key)
            except ClientError as exc:
                error_code = str(exc.response.get("Error", {}).get("Code", ""))
                if error_code in {"404", "NoSuchKey", "NotFound"}:
                    return None
                raise
        return S3ObjectMeta(
            content_length=int(resp.get("ContentLength", 0)),
            content_type=resp.get("ContentType"),
            etag=resp.get("ETag"),
        )

    async def copy_object(
        self,
        *,
        source_bucket: str,
        source_key: str,
        dest_bucket: str,
        dest_key: str,
        content_type: str | None = None,
        source_etag: str | None = None,
    ) -> None:
        """通过内网端点将校验通过的临时对象发布到目标正式键(支持传入 ETag 约束源对象未变更)"""
        request: CopyObjectRequestTypeDef = {
            "CopySource": {"Bucket": source_bucket, "Key": source_key},
            "Bucket": dest_bucket,
            "Key": dest_key,
        }
        if content_type is not None:
            request["ContentType"] = content_type
            request["MetadataDirective"] = "REPLACE"
        if source_etag is not None:
            request["CopySourceIfMatch"] = source_etag
        async with self._client() as client:
            await client.copy_object(**request)

    async def download_file(self, *, bucket: str, key: str, dest: Path) -> None:
        """通过内网端点流式下载对象到本地文件(供 Worker 重任务使用)"""
        dest.parent.mkdir(parents=True, exist_ok=True)
        async with self._client() as client:
            resp = await client.get_object(Bucket=bucket, Key=key)
            body = resp["Body"]
            with dest.open("wb") as fp:
                while chunk := await body.read(_DOWNLOAD_CHUNK_BYTES):
                    fp.write(chunk)

    async def upload_file(
        self,
        *,
        bucket: str,
        key: str,
        src: Path,
        content_type: str | None = None,
    ) -> None:
        """通过内网端点上传本地产物文件至对象存储(供 Worker 重任务使用)"""
        extra_args = {"ContentType": content_type} if content_type else None
        async with self._client() as client:
            await client.upload_file(str(src), bucket, key, ExtraArgs=extra_args)

    async def delete_objects(self, *, bucket: str, keys: Sequence[str]) -> list[str]:
        """通过内网端点批量删除对象(自动按 S3 单批 1000 上限切片), 返回删除失败的键列表"""
        if not keys:
            return []
        failed_keys: list[str] = []
        async with self._client() as client:
            for offset in range(0, len(keys), _S3_DELETE_BATCH_LIMIT):
                batch = keys[offset : offset + _S3_DELETE_BATCH_LIMIT]
                resp = await client.delete_objects(
                    Bucket=bucket,
                    Delete={"Objects": [{"Key": item} for item in batch], "Quiet": True},
                )
                for err in resp.get("Errors", []):
                    key = err.get("Key")
                    if key is not None:
                        failed_keys.append(key)
        return failed_keys

    async def delete_object(self, *, bucket: str, key: str) -> None:
        """删除单个对象(复用批量删除实现, 服务端明确返回失败时抛异常)"""
        failed_keys = await self.delete_objects(bucket=bucket, keys=[key])
        if failed_keys:
            raise StorageDeleteError(failed_keys)

    async def ping(self) -> bool:
        """探测公开桶与私有桶内网连通性"""
        async with self._client() as client:
            await client.head_bucket(Bucket=self.public_bucket)
            await client.head_bucket(Bucket=self.private_bucket)
        return True


def create_storage(settings: Settings) -> S3Storage:
    """创建全局对象存储网关实例"""
    return S3Storage(settings)


def get_storage(request: Request) -> S3Storage:
    """从应用生命周期状态获取对象存储网关"""
    storage: S3Storage = request.app.state.storage
    return storage


StorageClient = Annotated[S3Storage, Depends(get_storage)]
