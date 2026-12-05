"""客户门户附件安全存储服务 — 支持本地 Vault 与 S3/MinIO/阿里云OSS（零依赖标准库 AWS SigV4）

通过环境变量无缝切换：
- NIVO_STORAGE_BACKEND=local（默认，使用本地安全目录 NIVO_UPLOAD_DIR 或 data/portal_uploads）
- NIVO_STORAGE_BACKEND=s3（兼容 MinIO / AWS S3 / Cloudflare R2 / 阿里云 OSS S3 端点）
  需配置：NIVO_S3_ENDPOINT, NIVO_S3_BUCKET, NIVO_S3_ACCESS_KEY, NIVO_S3_SECRET_KEY
  可选：NIVO_S3_REGION (默认 us-east-1), NIVO_S3_PREFIX (默认 nivo-portal)
"""
import hashlib
import hmac
import io
import os
import re
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from xml.parsers import expat as _xml_expat
import zipfile
from datetime import datetime, timezone
from typing import Optional

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_UPLOAD_ROOT = os.path.join(_PROJECT_ROOT, "data", "portal_uploads")

ALLOWED_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".pdf", ".xlsx", ".xls", ".csv", ".txt",
}
MAX_FILE_BYTES = 10 * 1024 * 1024  # 10 MB


def _backend_mode() -> str:
    """读取当前附件存储后端模式配置（local 本地目录或 s3 对象存储）。"""
    return (os.getenv("NIVO_STORAGE_BACKEND") or "local").strip().lower()


def _upload_root() -> str:
    """获取并确保本地附件上传根目录存在，返回规范化绝对路径。"""
    root = os.getenv("NIVO_UPLOAD_DIR") or DEFAULT_UPLOAD_ROOT
    os.makedirs(root, exist_ok=True)
    return os.path.abspath(root)


def _sanitize_filename(name: str) -> str:
    """清洗上传文件名，剥离路径片段与危险字符防止路径穿越攻击。"""
    base = os.path.basename(str(name or "").strip())
    if not base:
        return "upload.bin"
    cleaned = re.sub(r"[^\w.\-\u4e00-\u9fff]+", "_", base)
    return cleaned[:120] or "upload.bin"


def _validate_file_signature(ext: str, content: bytes) -> None:
    """校验文件内容魔数/结构签名与扩展名一致，拒绝将脚本/可执行体伪装成 PDF/图片/表格上传。"""
    head = content[:16]
    if ext == ".pdf":
        if not content.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"%PDF-"):
            raise ValueError("文件内容与 .pdf 扩展名不匹配，请上传有效的 PDF 文件")
    elif ext == ".png":
        if not head.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("文件内容与 .png 扩展名不匹配，请上传有效的 PNG 图片")
    elif ext in (".jpg", ".jpeg"):
        if not head.startswith(b"\xff\xd8\xff"):
            raise ValueError("文件内容与 JPEG 扩展名不匹配，请上传有效的 JPG/JPEG 图片")
    elif ext == ".webp":
        if not (len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
            raise ValueError("文件内容与 .webp 扩展名不匹配，请上传有效的 WebP 图片")
    elif ext == ".xlsx":
        if not (head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06")):
            raise ValueError("文件内容与 .xlsx 扩展名不匹配，请上传有效的 Excel 文件")
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                infos = zf.infolist()
                if not infos or len(infos) > 2000:
                    raise ValueError("Excel 文件结构异常，请上传有效的 .xlsx 工作簿")
                total_uncompressed = sum(max(0, int(info.file_size)) for info in infos)
                if total_uncompressed > 100 * 1024 * 1024:
                    raise ValueError("Excel 解压体积超出安全上限，已拒绝上传")
                info_by_name = {info.filename.replace("\\", "/"): info for info in infos}

                def _parse_ooxml_xml(member_name: str, expected_roots: Optional[set[str]] = None):
                    """读取并解析指定 OOXML 部件 XML，同时执行防 XXE/DTD 实体禁令与根节点校验。"""
                    info = info_by_name.get(member_name)
                    if info is None or info.file_size <= 0 or info.file_size > 10 * 1024 * 1024:
                        raise ValueError(f"Excel 缺少有效 OOXML 部件 {member_name}")
                    raw_xml = zf.read(info)
                    if not raw_xml.strip():
                        raise ValueError(f"Excel 必需 XML 部件 {member_name} 为空")

                    def _forbid_dtd(*_args, **_kwargs):
                        """Expat 回调钩子：检测到任何 DTD 或实体声明即立即拒绝解析。"""
                        raise ValueError(f"Excel XML 部件 {member_name} 禁止包含 DTD 或实体声明")

                    # 使用标准库公开接口 xml.parsers.expat.ParserCreate() 执行跨编码 DTD/实体禁令检查
                    # （不依赖纯 Python ElementTree 的私有 .parser 属性，确保 C 加速 _elementtree 与纯 Python 均 100% 兼容）
                    expat_parser = _xml_expat.ParserCreate()
                    expat_parser.StartDoctypeDeclHandler = _forbid_dtd
                    expat_parser.EntityDeclHandler = _forbid_dtd
                    expat_parser.UnparsedEntityDeclHandler = _forbid_dtd
                    expat_parser.ExternalEntityRefHandler = _forbid_dtd
                    expat_parser.NotationDeclHandler = _forbid_dtd
                    try:
                        expat_parser.Parse(raw_xml, True)
                        root = ET.fromstring(raw_xml)
                    except ValueError:
                        raise
                    except (ET.ParseError, _xml_expat.ExpatError, LookupError, UnicodeError) as exc:
                        raise ValueError(f"Excel 必需 XML 部件 {member_name} 解析失败或编码无效") from exc
                    if root is None:
                        raise ValueError(f"Excel 必需 XML 部件 {member_name} 缺少根节点")
                    local_root = root.tag.rsplit("}", 1)[-1]
                    if expected_roots is not None and local_root not in expected_roots:
                        raise ValueError(f"Excel XML 部件 {member_name} 根节点无效: {local_root}")
                    return root, local_root

                # 1) 校验 [Content_Types].xml 合法非空、无任何编码 DTD/实体声明，且声明了电子表格内容类型
                ct_root, _ = _parse_ooxml_xml("[Content_Types].xml", {"Types"})
                ct_children = list(ct_root)
                has_sheet_ct = any(
                    (
                        "spreadsheetml" in (el.attrib.get("ContentType", "").lower())
                        or "xl/workbook.xml" in (el.attrib.get("PartName", "").lower())
                    )
                    for el in ct_children
                )
                if not ct_children or not has_sheet_ct:
                    raise ValueError("Excel [Content_Types].xml 缺少有效的电子表格内容类型声明")

                # 2) 校验 xl/workbook.xml 合法非空、无 DTD/实体声明，且包含至少一个工作表声明 <sheet>
                wb_root, _ = _parse_ooxml_xml("xl/workbook.xml", {"workbook"})
                has_sheet_decl = any(el.tag.rsplit("}", 1)[-1] == "sheet" for el in wb_root.iter())
                if not has_sheet_decl:
                    raise ValueError("Excel xl/workbook.xml 缺少有效的工作表定义")

                # 3) 对可选关系部件也执行解析层 DTD/实体禁令
                for rel_member in ("_rels/.rels", "xl/_rels/workbook.xml.rels"):
                    if rel_member in info_by_name:
                        _parse_ooxml_xml(rel_member, {"Relationships"})

                # 4) 校验全部工作表/图表 XML 候选部件（拒绝任意部件中的 DTD/实体/坏编码/坏 XML），并确认至少存在 1 个有效 worksheet/chartsheet
                sheet_members = sorted(
                    name for name in info_by_name
                    if (name.startswith("xl/worksheets/") or name.startswith("xl/chartsheets/"))
                    and name.endswith(".xml")
                )
                if not sheet_members:
                    raise ValueError("Excel 文件缺少有效的工作表 XML 部件")
                valid_sheet_count = 0
                for sm in sheet_members:
                    _, sm_root = _parse_ooxml_xml(sm, expected_roots=None)
                    if (sm.startswith("xl/worksheets/") and sm_root == "worksheet") or (
                        sm.startswith("xl/chartsheets/") and sm_root == "chartsheet"
                    ):
                        valid_sheet_count += 1
                if valid_sheet_count < 1:
                    raise ValueError("Excel 文件未包含任何有效的工作表或图表工作表 XML")
        except zipfile.BadZipFile as exc:
            raise ValueError("文件内容损坏或并非有效的 .xlsx 文件") from exc
    elif ext == ".xls":
        if not head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
            raise ValueError("文件内容与 .xls 扩展名不匹配，请上传有效的 Excel 文件")
    elif ext in (".csv", ".txt"):
        if b"\x00" in content:
            raise ValueError(f"文件内容包含非法二进制 NUL 字节，不符合 {ext} 文本格式")
        decoded = None
        for enc in ("utf-8-sig", "gb18030"):
            try:
                decoded = content.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if decoded is None:
            raise ValueError(f"无法解析 {ext} 文本编码，请确认上传有效文本文件")


# ── 纯标准库 AWS Signature Version 4 客户端（兼容 MinIO / S3 / R2 / OSS） ──

def _hmac_sha256(key: bytes, msg: str) -> bytes:
    """计算 AWS SigV4 签名所需的二进制 HMAC-SHA256 摘要。"""
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _s3_config() -> dict:
    """读取并校验 S3 / MinIO 兼容对象存储的连接端点与密钥配置。"""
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
        """校验文件体积上限、扩展名白名单与真实文件魔数后安全落盘上传附件。"""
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
        _validate_file_signature(ext, content)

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
        """解析本地附件存储路径并用 commonpath 严防目录穿越访问。"""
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
        """按存储路径安全读取本地或 S3 对象存储中的附件原始字节内容。"""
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

    @staticmethod
    def delete_file(stored_path: Optional[str]) -> bool:
        """按存储路径安全删除本地附件或 S3/OSS 对象（带 AWS SigV4 签名 DELETE）。"""
        if not stored_path:
            return False
        if stored_path.startswith("s3://"):
            cfg = _s3_config()
            rest = stored_path[5:]
            bucket, _, obj_key = rest.partition("/")
            if bucket and bucket != cfg["bucket"]:
                cfg = {**cfg, "bucket": bucket}
            url, headers = _sign_s3_request("DELETE", obj_key, payload=b"", cfg=cfg)
            req = urllib.request.Request(url, headers=headers, method="DELETE")
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status in (200, 202, 204)
        abs_path = StorageService.resolve_safe_path(stored_path)
        if not abs_path:
            return False
        os.remove(abs_path)
        return True
