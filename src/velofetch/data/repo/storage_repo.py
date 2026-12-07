import os
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import aioboto3
from boto3.s3.transfer import TransferConfig
from botocore.config import Config

from velofetch.domain.repo.interfaces import MediaStorageRepository
from velofetch.domain.usecase.upload_policy import build_adaptive_upload_plan
from velofetch.utils.config import Settings
from velofetch.utils.logger import get_logger

log = get_logger(__name__)


class _ProgressFileReader:
    """Wrap a binary file object to emit granular byte-level upload progress."""

    def __init__(
        self,
        file_obj: Any,
        total_size: int,
        callback: Callable[[int, int], None] | None,
    ) -> None:
        self._file = file_obj
        self._total = total_size
        self._callback = callback
        self._read_bytes = 0

    def read(self, size: int = -1) -> bytes:
        chunk = self._file.read(size)
        if chunk and self._callback is not None:
            self._read_bytes += len(chunk)
            self._callback(self._read_bytes, self._total)
        return chunk

    def seek(self, offset: int, whence: int = 0) -> int:
        pos = self._file.seek(offset, whence)
        if whence == 0:
            self._read_bytes = pos
        return pos

    def tell(self) -> int:
        return self._file.tell()


class R2MediaStorageRepositoryImpl(MediaStorageRepository):
    """Uploads finished media or ZIP archives to Cloudflare R2 using cost-aware adaptive chunking."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def store_and_sign(
        self,
        local_path: str,
        download_filename: str,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> str:
        object_key = f"downloads/{os.path.basename(local_path)}"

        if not (
            self._settings.r2_endpoint_url
            and self._settings.r2_access_key_id
            and self._settings.r2_secret_access_key
        ):
            log.info(
                "storage_not_configured_using_local_fallback", object_key=object_key
            )
            return f"/api/v1/files/{os.path.basename(local_path)}"

        file_size = os.path.getsize(local_path) if os.path.exists(local_path) else 0
        plan = build_adaptive_upload_plan(file_size)

        transfer_config = TransferConfig(
            multipart_threshold=plan.multipart_threshold_bytes,
            multipart_chunksize=plan.chunk_size_bytes,
            max_concurrency=plan.max_concurrency,
            use_threads=plan.use_multipart,
        )

        boto_config = Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            max_pool_connections=max(10, plan.max_concurrency * 2),
            retries={"max_attempts": 3, "mode": "adaptive"},
        )

        if local_path.endswith(".zip"):
            content_type = "application/zip"
        elif local_path.endswith(".mp3"):
            content_type = "audio/mpeg"
        else:
            content_type = "video/mp4"

        uploaded_bytes = 0

        def _on_bytes_transferred(bytes_amount: int) -> None:
            nonlocal uploaded_bytes
            uploaded_bytes += bytes_amount
            if progress_callback and file_size > 0:
                progress_callback(min(uploaded_bytes, file_size), file_size)

        log.info(
            "r2_adaptive_upload_started",
            object_key=object_key,
            file_size_mb=round(file_size / (1024 * 1024), 2),
            multipart=plan.use_multipart,
            chunk_mb=round(plan.chunk_size_bytes / (1024 * 1024), 1),
            concurrency=plan.max_concurrency,
            estimated_parts=plan.estimated_parts,
        )

        session = aioboto3.Session()
        try:
            async with session.client(
                "s3",
                endpoint_url=self._settings.r2_endpoint_url,
                aws_access_key_id=self._settings.r2_access_key_id,
                aws_secret_access_key=self._settings.r2_secret_access_key,
                config=boto_config,
                region_name=self._settings.r2_region_name,
            ) as s3:
                await s3.upload_file(
                    Filename=local_path,
                    Bucket=self._settings.r2_bucket_name,
                    Key=object_key,
                    ExtraArgs={"ContentType": content_type},
                    Config=transfer_config,
                    Callback=_on_bytes_transferred if progress_callback else None,
                )

                disposition = f"attachment; filename*=UTF-8''{quote(download_filename)}"
                presigned_url: str = await s3.generate_presigned_url(
                    ClientMethod="get_object",
                    Params={
                        "Bucket": self._settings.r2_bucket_name,
                        "Key": object_key,
                        "ResponseContentDisposition": disposition,
                    },
                    ExpiresIn=self._settings.r2_presigned_ttl_seconds,
                )
        finally:
            if os.path.exists(local_path):
                os.remove(local_path)

        return presigned_url
