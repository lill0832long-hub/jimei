"""客户门户附件安全存储服务（本地目录 Vault，支持后续无缝切换 OSS / MinIO）"""
import hashlib
import os
import re
import uuid
from datetime import datetime
from typing import Optional

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_UPLOAD_ROOT = os.path.join(_PROJECT_ROOT, "data", "portal_uploads")

ALLOWED_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".pdf", ".xlsx", ".xls", ".csv", ".txt",
}
MAX_FILE_BYTES = 10 * 1024 * 1024  # 10 MB


def _upload_root() -> str:
    root = os.getenv("NIVO_UPLOAD_DIR") or DEFAULT_UPLOAD_ROOT
    os.makedirs(root, exist_ok=True)
    return os.path.abspath(root)


def _sanitize_filename(name: str) -> str:
    base = os.path.basename(str(name or "").strip())
    if not base:
        return "upload.bin"
    # 保留中英文、数字、点、下划线与连字符
    cleaned = re.sub(r"[^\w.\-\u4e00-\u9fff]+", "_", base)
    return cleaned[:120] or "upload.bin"


class StorageService:
    """附件安全读写抽象层（含扩展名白名单、体积上限、路径穿越防护）"""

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
        rel_dir = os.path.join(f"ledger_{int(ledger_id)}", ym)
        root = _upload_root()
        target_dir = os.path.join(root, rel_dir)
        os.makedirs(target_dir, exist_ok=True)

        unique_name = f"{datetime.now().strftime('%d%H%M%S')}_{uuid.uuid4().hex[:8]}_{safe_name}"
        abs_path = os.path.abspath(os.path.join(target_dir, unique_name))
        if not abs_path.startswith(root):
            raise ValueError("非法存储路径")

        with open(abs_path, "wb") as fh:
            fh.write(content)

        rel_path = os.path.relpath(abs_path, root).replace("\\", "/")
        sha256 = hashlib.sha256(content).hexdigest()
        return {
            "file_name": safe_name,
            "file_type": ext.lstrip("."),
            "file_size": size,
            "file_path": rel_path,
            "sha256": sha256,
        }

    @staticmethod
    def resolve_safe_path(stored_rel_path: Optional[str]) -> Optional[str]:
        if not stored_rel_path:
            return None
        root = _upload_root()
        candidate = os.path.abspath(os.path.join(root, stored_rel_path))
        if not candidate.startswith(root) or not os.path.isfile(candidate):
            return None
        return candidate
