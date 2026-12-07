import os
from urllib.parse import quote

import aioboto3
from botocore.config import Config

from velofetch.domain.repo.interfaces import MediaStorageRepository
from velofetch.utils.config import Settings
from velofetch.utils.logger import get_logger

log = get_logger(__name__)


class R2MediaStorageRepositoryImpl(MediaStorageRepository):
    """Uploads finished media or ZIP archives to S3-compatible storage (Supabase / R2)."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def store_and_sign(self, local_path: str, download_filename: str) -> str:
        object_key = f"downloads/{os.path.basename(local_path)}"

        if not (
            self._settings.r2_endpoint_url
            and self._settings.r2_access_key_id
            and self._settings.r2_secret_access_key
        ):
            log.info("storage_not_configured_using_local_fallback", object_key=object_key)
            return f"/api/v1/files/{os.path.basename(local_path)}"

        session = aioboto3.Session()
        boto_config = Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            retries={"max_attempts": 3},
        )

        if local_path.endswith(".zip"):
            content_type = "application/zip"
        elif local_path.endswith(".mp3"):
            content_type = "audio/mpeg"
        else:
            content_type = "video/mp4"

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

        if os.path.exists(local_path):
            os.remove(local_path)

        return presigned_url
