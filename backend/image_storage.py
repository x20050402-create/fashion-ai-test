import os
import hashlib
import re
import time
from dataclasses import dataclass


TOS_PRESIGNED_URL_EXPIRES_SECONDS = 300


class TosStorageConfigError(RuntimeError):
    pass


class TosStorageError(RuntimeError):
    pass


@dataclass(frozen=True)
class TosStorageConfig:
    access_key: str
    secret_key: str
    endpoint: str
    region: str
    bucket: str


def is_tos_storage_enabled() -> bool:
    return os.getenv("IMAGE_STORAGE_BACKEND", "").strip().lower() == "tos"


def get_tos_config() -> TosStorageConfig:
    config = TosStorageConfig(
        access_key=os.getenv("TOS_ACCESS_KEY", "").strip(),
        secret_key=os.getenv("TOS_SECRET_KEY", "").strip(),
        endpoint=os.getenv("TOS_ENDPOINT", "").strip(),
        region=os.getenv("TOS_REGION", "").strip(),
        bucket=os.getenv("TOS_BUCKET", "").strip(),
    )
    missing = [
        name
        for name, value in (
            ("TOS_ACCESS_KEY", config.access_key),
            ("TOS_SECRET_KEY", config.secret_key),
            ("TOS_ENDPOINT", config.endpoint),
            ("TOS_REGION", config.region),
            ("TOS_BUCKET", config.bucket),
        )
        if not value
    ]
    if missing:
        raise TosStorageConfigError(f"Missing TOS environment variables: {', '.join(missing)}")
    return config


def build_tos_object_key(user_id: int, generation_id: str, image_index: int, extension: str) -> str:
    normalized_extension = extension if extension.startswith(".") else f".{extension}"
    return f"generated_images/{user_id}/{generation_id}/image_{image_index}{normalized_extension}"


def parse_tos_image_filename(filename: str) -> tuple[str, int, str] | None:
    stem, dot, extension = filename.rpartition(".")
    if not dot:
        return None
    generation_id, separator, index_text = stem.rpartition("_")
    if not separator or len(generation_id) != 32:
        return None
    try:
        image_index = int(index_text)
    except ValueError:
        return None
    if image_index not in {1, 2, 3, 4}:
        return None
    return generation_id, image_index, f".{extension.lower()}"


class TosStorageClient:
    def __init__(self, config: TosStorageConfig | None = None) -> None:
        self.config = config or get_tos_config()
        self._client = None

    @property
    def client(self):
        if self._client is None:
            try:
                import tos
            except ImportError as exc:
                raise TosStorageConfigError("The tos Python SDK is not installed.") from exc
            self._client = tos.TosClientV2(
                self.config.access_key,
                self.config.secret_key,
                self.config.endpoint,
                self.config.region,
            )
        return self._client

    def put_image(self, object_key: str, image_bytes: bytes, content_type: str) -> None:
        try:
            try:
                self.client.put_object(
                    self.config.bucket,
                    object_key,
                    content=image_bytes,
                    content_type=content_type,
                )
            except TypeError as exc:
                if "content_type" not in str(exc):
                    raise
                self.client.put_object(self.config.bucket, object_key, content=image_bytes)
        except Exception as exc:
            raise TosStorageError(f"TOS upload failed for object_key={object_key}") from exc

    def delete_object(self, object_key: str) -> None:
        try:
            self.client.delete_object(self.config.bucket, object_key)
        except Exception as exc:
            raise TosStorageError(f"TOS delete failed for object_key={object_key}") from exc

    def delete_object_if_exists(self, object_key: str) -> None:
        """A missing object is safe to retry; all other SDK errors propagate."""
        try:
            self.client.delete_object(self.config.bucket, object_key)
        except Exception as exc:
            if _is_tos_missing_object_error(exc):
                return
            raise TosStorageError(f"TOS delete failed for object_key={object_key}") from exc

    def object_exists(self, object_key: str) -> bool:
        try:
            self.client.head_object(self.config.bucket, object_key)
            return True
        except Exception as exc:
            if _is_tos_not_found_error(exc):
                return False
            raise TosStorageError(f"TOS head failed for object_key={object_key}") from exc

    def presigned_get_url(self, object_key: str, expires: int = TOS_PRESIGNED_URL_EXPIRES_SECONDS) -> str:
        try:
            import tos

            output = self.client.pre_signed_url(
                tos.HttpMethodType.Http_Method_Get,
                bucket=self.config.bucket,
                key=object_key,
                expires=expires,
            )
        except Exception as exc:
            raise TosStorageError(f"TOS presigned URL failed for object_key={object_key}") from exc

        signed_url = getattr(output, "signed_url", "")
        if not signed_url:
            raise TosStorageError(f"TOS presigned URL response was empty for object_key={object_key}")
        return str(signed_url)


def _is_tos_not_found_error(exc: Exception) -> bool:
    status_code = getattr(exc, "status_code", None)
    code = str(getattr(exc, "code", "")).lower()
    message = str(getattr(exc, "message", "") or exc).lower()
    return status_code == 404 or code in {"nosuchkey", "notfound"} or "not found" in message


def _is_tos_missing_object_error(exc: Exception) -> bool:
    code = str(getattr(exc, "code", "") or "").lower()
    return code in {"nosuchkey", "nosuchobject"} or (
        getattr(exc, "status_code", None) == 404 and code == "notfound"
    )


def build_original_object_key(user_id, generation_id, role, extension):
    if (int(user_id) <= 0 or not re.fullmatch('[0-9a-f]{32}',generation_id)
            or role not in ('front','back') or extension not in ('jpg','png','webp')):
        raise ValueError('Invalid original image identity.')
    return f'original_images/{user_id}/{generation_id}/{role}.{extension}'


class OriginalUploadUncertain(TosStorageError):
    """A failed PUT may still be committing remotely; never release deletion protection."""


class OriginalUploadRejected(TosStorageError):
    """A definitive service rejection, with no remotely pending write."""


class OriginalImageStorage(TosStorageClient):
    """Dedicated bounded transport; generated-image transport is unchanged."""
    @property
    def client(self):
        if self._client is None:
            import tos
            self._client = tos.TosClientV2(self.config.access_key,self.config.secret_key,
                self.config.endpoint,self.config.region,connection_time=5,socket_timeout=15,max_retry_count=0)
        return self._client

    def prepare(self):
        # Validate/construct the SDK before recording that a PUT may be in flight.
        self.client

    def put_image(self, object_key, image_bytes, content_type):
        client = self.client  # Configuration failure occurs before a PUT is attempted.
        try:
            client.put_object(self.config.bucket,object_key,content=image_bytes,content_type=content_type)
        except Exception as exc:
            from tos.exceptions import TosServerError
            # Only explicit precondition/authentication/validation rejections.
            # Timeouts, transport failures and 5xx remain ambiguous.
            if (isinstance(exc, TosServerError) and exc.status_code in (400,401,403,404,405,413)
                    and exc.code in {'AccessDenied','InvalidAccessKeyId','SignatureDoesNotMatch',
                                     'InvalidArgument','InvalidRequest','NoSuchBucket',
                                     'MethodNotAllowed','EntityTooLarge'}):
                raise OriginalUploadRejected('Original PUT rejected.') from exc
            raise OriginalUploadUncertain('Original PUT outcome unknown.') from exc

    def read_verified(self, object_key, expected_bytes, expected_sha256):
        if not 0 < expected_bytes <= 15 * 1024 * 1024:
            raise TosStorageError('Invalid original size.')
        output = None
        try:
            output = self.client.get_object(self.config.bucket,object_key)
            digest, count, chunks = hashlib.sha256(), 0, []
            deadline = time.monotonic() + 30
            while True:
                chunk = output.read(64 * 1024)
                if time.monotonic() > deadline:
                    raise TosStorageError('Original GET deadline exceeded.')
                if not chunk:
                    break
                count += len(chunk)
                if count > expected_bytes:
                    raise TosStorageError('Original length mismatch.')
                digest.update(chunk)
                chunks.append(chunk)
            if count != expected_bytes or digest.hexdigest() != expected_sha256:
                raise TosStorageError('Original SHA-256 mismatch.')
            return b''.join(chunks)
        except TosStorageError:
            raise
        except Exception as exc:
            raise TosStorageError('Original GET verification failed.') from exc
        finally:
            # SDK output has no public close; close its response stream if provided.
            closer = getattr(output,'close',None)
            if closer is None:
                closer = getattr(getattr(getattr(output,'content',None),'resp',None),'close',None)
            if closer:
                closer()

    def close(self):
        if self._client is not None:
            self._client.close()
