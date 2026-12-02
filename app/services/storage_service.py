"""客户门户附件安全存储服务 — 支持本地 Vault 与 S3/MinIO/阿里云OSS（零依赖标准库 AWS SigV4）

通过环境变量无缝切换：
- NIVO_STORAGE_BACKEND=local（默认，使用本地安全目录 NIVO_UPLOAD_DIR 或 data/portal_uploads）
- NIVO_STORAGE_BACKEND=s3（兼容 MinIO / AWS S3 / Cloudflare R2 / 阿里云 OSS S3 端点）
  需配置：NIVO_S3_ENDPOINT, NIVO_S3_BUCKET, NIVO_S3_ACCESS_KEY, NIVO_S3_SECRET_KEY
  可选：NIVO_S3_REGION (默认 us-east-1), NIVO_S3_PREFIX (默认 nivo-portal)
"""
import hashlib
import hmac
import os
import re
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Optional

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_UPLOAD_ROOT = os.path.join(_PROJECT_ROOT, "data", "portal_uploads")

ALLOWED_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".pdf", ".xlsx", ".xls", ".csv", ".txt",
}
MAX_FILE_BYTES = 10 * 1024 * 1024  # 10 MB


def _backend_mode() -> str:
    return (os.getenv("NIVO_STORAGE_BACKEND") or "local").strip().lower()


def _upload_root() -> str:
    root = os.getenv("NIVO_UPLOAD_DIR") or DEFAULT_UPLOAD_ROOT
    os.makedirs(root, exist_ok=True)
    return os.path.abspath(root)


def _sanitize_filename(name: str) -> str:
    base = os.path.basename(str(name or "").strip())
    if not base:
        return "upload.bin"
    cleaned = re.sub(r"[^\w.\-\u4e00-\u9fff]+", "_", base)
    return cleaned[:120] or "upload.bin"


# ── 纯标准库 AWS Signature Version 4 客户端（兼容 MinIO / S3 / R2 / OSS） ──

def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _s3_config() -> dict:
    endpoint = (os.getenv("NIVO_S3_ENDPOINT") or "").strip().rstrip("/")
    bucket = (os.getenv("NIVO_S3_BUCKET") or "").strip()
    access_key = (os.getenv("NIVO_S3_ACCESS_KEY") or "").strip()
    secret_key = (os.getenv("NIVO_S3_SECRET_KEY") or "").strip()
    region = (os.getenv("NIVO_S3_REGION") or "us-east-1").strip()
    prefix = (os.getenv("NIVO_S3_PREFIX") or "nivo-portal").strip().strip("/")
    if not (endpoint and bucket and access_key and secret_key):
        raise ValueError("启用 S3/OSS 存储须配置 NIVO_S3_ENDPOINT / NIVO_S3_BUCKET / NIVO_S3_ACCESS_KEY / NIVO_S3_SECRET_KEY")
    return {
        "endpoint": endpoint,
        "bucket": bucket,
        "access_key": access_key,
        "secret_key": secret_key,
        "region": region,
        "prefix": prefix,
    }


def _sign_s3_request(
    method: str,
    object_key: str,
    payload: bytes = b"",
    content_type: str = "application/octet-stream",
    cfg: Optional[dict] = None,
) -> tuple[str, dict]:
    """构造 Path-Style S3 AWS SigV4 请求 URL 与签名头。"""
    c = cfg or _s3_config()
    parsed = urllib.parse.urlparse(c["endpoint"])
    host = parsed.netloc
    key_clean = object_key.lstrip("/")
    quoted_key = urllib.parse.quote(key_clean, safe="/-_.~")
    canonical_uri = f"/{c['bucket']}/{quoted_key}"
    url = f"{c['endpoint']}{canonical_uri}"

    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(payload).hexdigest()

    canonical_headers = f"host:{host}\nx-amz-content-sha256:{payload_hash}\nx-amz-date:{amz_date}\n"
    signed_headers = "host;x-amz-content-sha256;x-amz-date"
    canonical_request = "\n".join([
        method.upper(),
        canonical_uri,
        "",
        canonical_headers,
        signed_headers,
        payload_hash,
    ])
    credential_scope = f"{date_stamp}/{c['region']}/s3/aws4_request"
    string_to_sign = "\n".join([
        "AWS4-HMAC-SHA256",
        amz_date,
        credential_scope,
        hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
    ])
    k_date = _hmac_sha256(("AWS4" + c["secret_key"]).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, c["region"])
    k_service = _hmac_sha256(k_region, "s3")
    k_signing = _hmac_sha256(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    auth_header = (
        f"AWS4-HMAC-SHA256 Credential={c['access_key']}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    headers = {
        "Host": host,
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_hash,
        "Authorization": auth_header,
    }
    if method.upper() == "PUT":
        headers["Content-Type"] = content_type
    return url, headers


class StorageService:
    """附件安全读写抽象层（本地 Vault + S3/MinIO/OSS 双后端，含白名单、体积上限与路径穿越防护）"""

    @staticmethod
    def save_upload(ledger_id: int, original_name: str, content: bytes) -> dict:
        if content is None:
            raise ValueError("上传文件内容不能为空")
        size = len(content)
        if size == 0:
            raise ValueError("上传文件内容为空（0 字节）")
        if size > MAX_FILE_BYTES:
            raise ValueError(f"单个文件大小不能超过 {MAX_FILE_BYTES // (1024 * 1024)} MB")

        safe_name = _sanitize_filename(original_name)
        ext = os.path.splitext(safe_name)[1].lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise ValueError(f"不支持的文件类型 '{ext or '未知'}'，仅允许图片、PDF 及表格文档")

        ym = datetime.now().strftime("%Y%m")
        unique_name = f"{datetime.now().strftime('%d%H%M%S')}_{uuid.uuid4().hex[:8]}_{safe_name}"
        sha256 = hashlib.sha256(content).hexdigest()

        if _backend_mode() == "s3":
            cfg = _s3_config()
            prefix = f"{cfg['prefix']}/" if cfg["prefix"] else ""
            obj_key = f"{prefix}ledger_{int(ledger_id)}/{ym}/{unique_name}"
            url, headers = _sign_s3_request("PUT", obj_key, payload=content, cfg=cfg)
            req = urllib.request.Request(url, data=content, headers=headers, method="PUT")
            with urllib.request.urlopen(req, timeout=20) as resp:
                if resp.status not in (200, 201, 204):
                    raise RuntimeError(f"对象存储上传失败: HTTP {resp.status}")
            return {
                "file_name": safe_name,
                "file_type": ext.lstrip("."),
                "file_size": size,
                "file_path": f"s3://{cfg['bucket']}/{obj_key}",
                "sha256": sha256,
            }

        rel_dir = os.path.join(f"ledger_{int(ledger_id)}", ym)
        root = _upload_root()
        target_dir = os.path.join(root, rel_dir)
        os.makedirs(target_dir, exist_ok=True)

        abs_path = os.path.abspath(os.path.join(target_dir, unique_name))
        try:
            in_root = os.path.commonpath([root, abs_path]) == root
        except ValueError:
            in_root = False
        if not in_root:
            raise ValueError("非法存储路径")

        with open(abs_path, "wb") as fh:
            fh.write(content)

        rel_path = os.path.relpath(abs_path, root).replace("\\", "/")
        return {
            "file_name": safe_name,
            "file_type": ext.lstrip("."),
            "file_size": size,
            "file_path": rel_path,
            "sha256": sha256,
        }

    @staticmethod
    def resolve_safe_path(stored_path: Optional[str]) -> Optional[str]:
        if not stored_path or stored_path.startswith("s3://"):
            return None
        root = _upload_root()
        candidate = os.path.abspath(os.path.join(root, stored_path))
        try:
            in_root = os.path.commonpath([root, candidate]) == root
        except ValueError:
            in_root = False
        if not in_root or not os.path.isfile(candidate):
            return None
        return candidate

    @staticmethod
    def read_bytes(stored_path: Optional[str]) -> Optional[bytes]:
        if not stored_path:
            return None
        if stored_path.startswith("s3://"):
            cfg = _s3_config()
            rest = stored_path[5:]
            bucket, _, obj_key = rest.partition("/")
            if bucket and bucket != cfg["bucket"]:
                cfg = {**cfg, "bucket": bucket}
            url, headers = _sign_s3_request("GET", obj_key, payload=b"", cfg=cfg)
            req = urllib.request.Request(url, headers=headers, method="GET")
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    return resp.read()
            except Exception:
                return None
        abs_path = StorageService.resolve_safe_path(stored_path)
        if not abs_path:
            return None
        with open(abs_path, "rb") as fh:
            return fh.read()
