"""数电票全格式真实解析与一键批量生成凭证引擎（集成 PaddleOCR 离线中文 OCR）。

支持五种真实文件与场景解析（防 XXE / 防 ZIP 炸弹 / 零假数据伪造）：
1. 数电票标准 XML（国家税务总局 `<EInvoice>` / 传统增值税电子发票 XML）；
2. 数电票 PDF（优先 `pypdf` 文本直解析；无文字层扫描版 PDF 自动光栅化送入离线 PaddleOCR + Spatial KIE）；
3. 数电票 OFD（纯标准库 `zipfile` + 安全 XML 解析内嵌 2020 国标附件或 `Content.xml` 坐标文本还原）；
4. 拍照/扫描发票图片（JPG/PNG/WEBP/BMP，优先使用离线 PaddleOCR PP-OCRv4 ONNX + 2D Spatial KIE，
   零外部 API Key 开箱即用；若配置 `OPENAI_API_KEY` 则仅在离线低置信度时按需做二次校验）；
5. 银行电子回单与差旅/费用报销小票（`parse_receipt_bytes` + `create_voucher_from_receipt`）。
"""
import hashlib
import io
import json
import logging
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
import xml.parsers.expat as _xml_expat
import zipfile
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Optional

from app.repository.ai_repository import (
    invalidate_learned_memory,
    recommend_accounts_for_document,
)
from app.repository.invoice_repository import InvoiceRepository
from app.services import llm_service
from app.services._cache import invalidate_ledger_cache, run_async_write
from app.services._utils import run_async
from app.services.account_service import AccountService
from app.services.invoice_service import InvoiceService
from app.services.ledger_service import LedgerService
from app.services.ocr_engine import (
    detect_and_read_seal,
    extract_invoice_fields_spatial,
    is_ocr_available,
    parse_receipt_bytes,
    run_ocr_on_image_bytes,
    run_ocr_on_pdf_bytes,
    shrink_pymupdf_store,
)
from app.services.voucher_service import VoucherService
from app.utils.error_messages import friendly_error

logger = logging.getLogger(__name__)

_MAX_EINVOICE_BYTES = 20 * 1024 * 1024  # 单张数电票上传上限 20 MB
_MAX_OFD_UNCOMPRESSED = 100 * 1024 * 1024
_MAX_OFD_MEMBERS = 2000
_VLM_FUSION_CONF_THRESHOLD = 0.85  # Phase 3 置信度门控阈值（借鉴 PP-ChatOCRv4 integration 策略）

_invoice_repo = InvoiceRepository()

# 常见费用/资产关键词 → 智能科目匹配规则（同时兼容小企业准则 5xxx 与一般企业准则 6xxx）
_EXPENSE_SUBJECT_RULES = (
    (("办公", "文具", "打印", "耗材", "软件", "云服务", "信息", "技术服务", "咨询", "法律", "审计", "物业", "水电", "电费", "房租", "租赁", "通讯", "电信", "联通", "移动", "快递", "邮寄", "会议", "培训", "差旅", "住宿", "餐饮", "客运", "通行费"), ("6602", "5602"), "管理费用"),
    (("广告", "推广", "营销", "宣传", "展位", "运费", "物流", "运输", "包装", "佣金"), ("6601", "5601"), "销售费用"),
    (("手续费", "利息", "银行服务"), ("6603", "5603"), "财务费用"),
    (("电脑", "服务器", "设备", "机器", "仪器", "车辆", "家具", "空调"), ("1601",), "固定资产"),
    (("原材料", "钢材", "配件", "零件", "材料", "化工"), ("1403",), "原材料"),
    (("商品", "货物", "服装", "食品", "电子产品", "百货", "日用品"), ("1405",), "库存商品"),
)


def _money_float(val) -> float:
    """将文本或数值安全解析为两位小数浮点金额，非法值返回 0.0。"""
    if val is None or val == "":
        return 0.0
    text = str(val).strip().replace(",", "").replace("￥", "").replace("¥", "").replace("元", "")
    if not text:
        return 0.0
    try:
        dec = Decimal(text).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return float(dec)
    except (InvalidOperation, ValueError):
        return 0.0


def _normalize_date(raw: str) -> str:
    """将常见中文/斜杠/紧凑格式开票日期统一规范化为 YYYY-MM-DD。"""
    s = str(raw or "").strip()
    if not s:
        return date.today().isoformat()
    m = re.search(r"(\d{4})\s*[-/年.]\s*(\d{1,2})\s*[-/月.]\s*(\d{1,2})", s)
    if m:
        yr, mn, dy = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1990 <= yr <= 2100 and 1 <= mn <= 12 and 1 <= dy <= 31:
            return f"{yr:04d}-{mn:02d}-{dy:02d}"
    m2 = re.search(r"\b(\d{4})(\d{2})(\d{2})\b", s)
    if m2:
        yr, mn, dy = int(m2.group(1)), int(m2.group(2)), int(m2.group(3))
        if 1990 <= yr <= 2100 and 1 <= mn <= 12 and 1 <= dy <= 31:
            return f"{yr:04d}-{mn:02d}-{dy:02d}"
    return date.today().isoformat()


def _safe_parse_xml(raw_bytes: bytes, label: str = "XML") -> ET.Element:
    """使用 Expat 禁用 DTD/实体声明后再解析 XML，彻底防范 XXE 与实体膨胀攻击。"""
    if not raw_bytes or not raw_bytes.strip():
        raise ValueError(f"{label} 文件内容为空")
    if len(raw_bytes) > _MAX_EINVOICE_BYTES:
        raise ValueError(f"{label} 文件体积超过 20 MB 上限")

    def _forbid_dtd(*_args, **_kwargs):
        """Expat 安全钩子：检测到 DTD 或实体声明立即拒绝解析。"""
        raise ValueError(f"{label} 文件禁止包含 DTD 或外部实体声明")

    expat_parser = _xml_expat.ParserCreate()
    expat_parser.StartDoctypeDeclHandler = _forbid_dtd
    expat_parser.EntityDeclHandler = _forbid_dtd
    expat_parser.UnparsedEntityDeclHandler = _forbid_dtd
    expat_parser.ExternalEntityRefHandler = _forbid_dtd
    expat_parser.NotationDeclHandler = _forbid_dtd
    try:
        expat_parser.Parse(raw_bytes, True)
        root = ET.fromstring(raw_bytes)
    except ValueError:
        raise
    except (ET.ParseError, _xml_expat.ExpatError, LookupError, UnicodeError) as exc:
        raise ValueError(f"{label} 文件格式损坏或编码无效，无法解析") from exc
    if root is None:
        raise ValueError(f"{label} 文件缺少有效根节点")
    return root


def _local_tag(tag: str) -> str:
    """剥离 XML 节点命名空间前缀并返回纯本地标签名。"""
    if "}" in tag:
        return tag.rsplit("}", 1)[-1]
    return tag


def _collect_xml_tag_map(root: ET.Element) -> dict[str, list[str]]:
    """递归收集 XML 树中所有叶子节点的文本值映射（键为小写本地标签名）。"""
    tag_map: dict[str, list[str]] = {}
    for elem in root.iter():
        txt = (elem.text or "").strip()
        if txt:
            key = _local_tag(elem.tag).lower()
            tag_map.setdefault(key, []).append(txt)
    return tag_map


def _first_tag_value(tag_map: dict[str, list[str]], candidates: tuple[str, ...]) -> str:
    """按候选标签优先级从 XML 标签映射中提取首个非空文本。"""
    for cand in candidates:
        vals = tag_map.get(cand.lower())
        if vals:
            return vals[0]
    return ""


def _parse_einvoice_xml_root(root: ET.Element) -> dict:
    """从已通过防 XXE 校验的数电票/增值税电子发票 XML 根节点提取全部结构化字段。"""
    tag_map = _collect_xml_tag_map(root)

    invoice_no = _first_tag_value(tag_map, (
        "einvoicenumber", "invoicenumber", "eiid", "fphm", "fp_hm", "invoiceno", "number",
    ))
    invoice_code = _first_tag_value(tag_map, (
        "invoicecode", "fpdm", "fp_dm", "einvoicecode",
    ))
    invoice_date_raw = _first_tag_value(tag_map, (
        "issuetime", "issuedate", "kprq", "invoicedate", "billingdate",
    ))
    seller_name = _first_tag_value(tag_map, (
        "sellername", "xsfmc", "xsf_mc", "salername", "xfmc",
    ))
    seller_tax_no = _first_tag_value(tag_map, (
        "selleridnum", "sellertaxid", "sellertaxno", "xsfnsrsbh", "xsf_nsrsbh", "salertaxno", "xfsbh",
    ))
    buyer_name = _first_tag_value(tag_map, (
        "buyername", "gmfmc", "gmf_mc", "purchasername", "gfmc",
    ))
    buyer_tax_no = _first_tag_value(tag_map, (
        "buyeridnum", "buyertaxid", "buyertaxno", "gmfnsrsbh", "gmf_nsrsbh", "purchasertaxno", "gfsbh",
    ))
    total_amount = _money_float(_first_tag_value(tag_map, (
        "totalamwithouttax", "taxexclusivetotalamount", "hjje", "amountwithouttax", "totalamount", "je",
    )))
    tax_amount = _money_float(_first_tag_value(tag_map, (
        "totaltaxam", "taxtotalamount", "hjse", "totaltaxamount", "taxamount", "se",
    )))
    total_with_tax = _money_float(_first_tag_value(tag_map, (
        "totaltax-includedamount", "totaltaxincludedamount", "taxinclusivetotalamount",
        "jshj", "totalwithtax", "totalamwithtax",
    )))
    category_text = _first_tag_value(tag_map, (
        "einvoicetype", "invoicetype", "invoicename", "fplx", "generalorvatlabel", "einvtypename", "type",
    ))
    remark = _first_tag_value(tag_map, ("remark", "bz", "note", "notes", "memo"))

    # 提取商品/服务项目明细行
    items: list[dict] = []
    item_tags = {"issuiteminformation", "iteminformation", "item", "fpxm", "detail", "goodsinfo"}
    for elem in root.iter():
        if _local_tag(elem.tag).lower() in item_tags:
            sub = _collect_xml_tag_map(elem)
            name = _first_tag_value(sub, ("itemname", "item", "xmmc", "goodsname", "name", "spmc"))
            amt = _money_float(_first_tag_value(sub, ("amount", "taxexclusiveamount", "xmje", "am", "je")))
            tax = _money_float(_first_tag_value(sub, ("comtaxam", "se", "taxamount", "taxam")))
            rate = _first_tag_value(sub, ("taxrate", "taxscheme", "slv", "sl"))
            if name or amt:
                items.append({
                    "name": name,
                    "amount": amt,
                    "tax_amount": tax,
                    "tax_rate": rate,
                })

    # 金额交叉补齐
    if total_with_tax <= 0 and total_amount > 0:
        total_with_tax = round(total_amount + tax_amount, 2)
    elif total_amount <= 0 and total_with_tax > 0:
        total_amount = round(max(total_with_tax - tax_amount, 0.0), 2)

    is_special = any(k in category_text for k in ("专用", "专票")) or category_text in ("01", "81", "31")
    if not category_text:
        category_text = "电子发票（增值税专用发票）" if is_special else "电子发票（普通发票）"

    return {
        "invoice_no": re.sub(r"[^A-Za-z0-9-]", "", invoice_no).upper(),
        "invoice_code": re.sub(r"[^A-Za-z0-9]", "", invoice_code),
        "invoice_date": _normalize_date(invoice_date_raw),
        "seller_name": seller_name,
        "seller_tax_no": seller_tax_no.upper(),
        "buyer_name": buyer_name,
        "buyer_tax_no": buyer_tax_no.upper(),
        "total_amount": total_amount,
        "tax_amount": tax_amount,
        "total_with_tax": total_with_tax,
        "invoice_category": category_text,
        "deductible_tax": bool(is_special),
        "items": items,
        "remark": remark,
    }


def _parse_chinese_invoice_text(raw_text: str) -> dict:
    """通过中国数电票与传统增值税电子发票文本规则提取核心结构化字段。"""
    text = str(raw_text or "").replace("\u3000", " ").replace("\r\n", "\n")
    compact = re.sub(r"[ \t]+", " ", text)

    # 1) 发票号码（优先显式标签，其次匹配 20 位全电票号）
    inv_no = ""
    m_no = re.search(r"发\s*票\s*号\s*码\s*[：:]\s*([0-9A-Za-z-]{8,24})", compact)
    if m_no:
        inv_no = m_no.group(1)
    else:
        m_20 = re.search(r"(?<!\d)(2\d{19})(?!\d)", compact)
        if m_20:
            inv_no = m_20.group(1)

    # 2) 发票代码（传统电子票 10-12 位，全电票无）
    inv_code = ""
    m_code = re.search(r"发\s*票\s*代\s*码\s*[：:]\s*([0-9]{10,12})", compact)
    if m_code:
        inv_code = m_code.group(1)

    # 3) 开票日期
    inv_date_raw = ""
    m_date = re.search(
        r"开\s*票\s*日\s*期\s*[：:]\s*(\d{4}\s*[年\-/.]\s*\d{1,2}\s*[月\-/.]\s*\d{1,2}\s*日?)",
        compact,
    )
    if m_date:
        inv_date_raw = m_date.group(1)
    else:
        m_date2 = re.search(r"(\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日|\d{4}-\d{2}-\d{2})", compact)
        if m_date2:
            inv_date_raw = m_date2.group(1)

    # 4) 购方 / 销方名称与税号（支持全电票并排两列或上下两段排布）
    names = [
        m.group(1).strip()
        for m in re.finditer(
            r"名\s*称\s*[：:]\s*([^\n：:]{2,80}?)(?=\s+(?:名\s*称|销\s*售\s*方|销\s*方|统一社会|纳税人|识\s*别\s*号)|$|\n)",
            compact,
        )
    ]
    tax_ids = [
        m.group(1).strip().upper()
        for m in re.finditer(
            r"(?:统一社会信用代码/纳税人识别号|纳税人识别号|税\s*号)\s*[：:]\s*([A-Z0-9]{15,20})",
            compact,
            re.IGNORECASE,
        )
    ]

    buyer_name = names[0] if len(names) >= 1 else ""
    seller_name = names[1] if len(names) >= 2 else ""
    buyer_tax_no = tax_ids[0] if len(tax_ids) >= 1 else ""
    seller_tax_no = tax_ids[1] if len(tax_ids) >= 2 else ""

    # 显式"购买方名称"/"销售方名称"兜底覆盖
    m_b = re.search(r"购\s*(?:买)?\s*方\s*名\s*称\s*[：:]\s*([^\n]{2,80})", compact)
    m_s = re.search(r"销\s*(?:售)?\s*方\s*名\s*称\s*[：:]\s*([^\n]{2,80})", compact)
    if m_b:
        buyer_name = m_b.group(1).strip()
    if m_s:
        seller_name = m_s.group(1).strip()

    # 5) 金额、税额与价税合计
    total_with_tax = 0.0
    m_gross = re.search(r"小\s*写\s*[）)）:：\s]*[¥￥]?\s*([0-9,]+(?:\.\d{1,2})?)", compact)
    if m_gross:
        total_with_tax = _money_float(m_gross.group(1))
    else:
        m_gross2 = re.search(r"价\s*税\s*合\s*计[^\n\d]{0,30}[¥￥]\s*([0-9,]+(?:\.\d{1,2})?)", compact)
        if m_gross2:
            total_with_tax = _money_float(m_gross2.group(1))

    total_amount = 0.0
    tax_amount = 0.0
    m_hj = re.search(
        r"合\s*计[^\n\d]{0,15}[¥￥]\s*([0-9,]+(?:\.\d{1,2})?)\s+[¥￥]\s*([0-9,]+(?:\.\d{1,2})?)",
        compact,
    )
    if m_hj:
        total_amount = _money_float(m_hj.group(1))
        tax_amount = _money_float(m_hj.group(2))
    else:
        m_net = re.search(r"(?:不含税金额|合\s*计\s*金\s*额)\s*[：:¥￥\s]*([0-9,]+(?:\.\d{1,2})?)", compact)
        m_tax = re.search(r"(?:合\s*计\s*税\s*额|税\s*额)\s*[：:¥￥\s]*([0-9,]+(?:\.\d{1,2})?)", compact)
        if m_net:
            total_amount = _money_float(m_net.group(1))
        if m_tax:
            tax_amount = _money_float(m_tax.group(1))

    if total_with_tax <= 0 and total_amount > 0:
        total_with_tax = round(total_amount + tax_amount, 2)
    elif total_amount <= 0 and total_with_tax > 0:
        total_amount = round(max(total_with_tax - tax_amount, 0.0), 2)
    elif tax_amount <= 0 and total_with_tax > total_amount > 0:
        tax_amount = round(total_with_tax - total_amount, 2)

    # 6) 提取商品/服务名称（如 *现代服务*软件技术服务）
    items = []
    for m_item in re.finditer(r"(\*[^*\n]{1,20}\*[^\s\n]{1,40})", compact):
        items.append({"name": m_item.group(1).strip(), "amount": 0.0, "tax_amount": 0.0, "tax_rate": ""})

    is_special = "专用发票" in compact or "专票" in compact
    category_text = "电子发票（增值税专用发票）" if is_special else "电子发票（普通发票）"

    remark = ""
    m_rmk = re.search(r"备\s*注\s*[：:]\s*([^\n]{1,120})", compact)
    if m_rmk:
        remark = m_rmk.group(1).strip()

    return {
        "invoice_no": re.sub(r"[^A-Za-z0-9-]", "", inv_no).upper(),
        "invoice_code": inv_code,
        "invoice_date": _normalize_date(inv_date_raw),
        "seller_name": seller_name,
        "seller_tax_no": seller_tax_no,
        "buyer_name": buyer_name,
        "buyer_tax_no": buyer_tax_no,
        "total_amount": total_amount,
        "tax_amount": tax_amount,
        "total_with_tax": total_with_tax,
        "invoice_category": category_text,
        "deductible_tax": bool(is_special),
        "items": items,
        "remark": remark,
    }


def _parse_einvoice_pdf_bytes(content: bytes) -> tuple[dict, str, str]:
    """优先使用 pypdf 直提取文字层；若为纯图片扫描版 PDF 则自动调用离线 PaddleOCR 识别。"""
    if not content.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"%PDF-"):
        raise ValueError("上传文件不是有效的 PDF 格式")
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(content))
        pages_text = [(pg.extract_text() or "") for pg in reader.pages[:10]]
    except Exception as exc:
        raise ValueError("PDF 发票内容损坏或已加密，无法读取") from exc
    full_text = "\n".join(pages_text).strip()

    # 若 pypdf 未解出 CJK Identity-H 字体文字，回退 PyMuPDF 毫秒级原生文本层提取
    if len(full_text) < 25:
        try:
            import pymupdf

            with pymupdf.open(stream=content, filetype="pdf") as fitz_doc:
                fitz_pages = [(fitz_doc[i].get_text("text") or "") for i in range(min(len(fitz_doc), 10))]
            fitz_text = "\n".join(fitz_pages).strip()
            if len(fitz_text) > len(full_text):
                full_text = fitz_text
        except Exception:
            pass
        finally:
            shrink_pymupdf_store()

    if len(full_text) >= 25:
        parsed_text = _parse_chinese_invoice_text(full_text)
        if parsed_text.get("invoice_no") or parsed_text.get("total_with_tax", 0) > 0:
            return parsed_text, "pdf_parser", "数电票 PDF 原文解析完成"
        # 原生文字层丰富且不含发票特征词（如企业制度/合同 PDF），避免误触发高耗时整本 OCR
        compact_native = re.sub(r"\s+", "", full_text)
        if len(compact_native) >= 120 and not re.search(r"发票号码|价税合计|增值税|开票日期|销货单位", compact_native):
            return parsed_text, "pdf_parser", "原生文本 PDF 未检出标准发票字段"

    # 无文字层或文字层提取不出票号与金额 -> 自动触发扫描 PDF 离线 PaddleOCR + 置信度门控 VLM 融合
    if is_ocr_available():
        try:
            ocr_res = run_ocr_on_pdf_bytes(content)
            if ocr_res.get("available") and ocr_res.get("lines"):
                spatial = extract_invoice_fields_spatial(ocr_res)
                spatial["ocr_fusion_source"] = "offline_ppocr"
                spatial["vlm_fusion_triggered"] = False
                if _should_trigger_vlm_fusion(spatial):
                    try:
                        import pymupdf

                        with pymupdf.open(stream=content, filetype="pdf") as doc:
                            if len(doc) > 0:
                                pix = doc[0].get_pixmap(matrix=pymupdf.Matrix(2.0, 2.0), alpha=False)
                                png_bytes = pix.tobytes("png")
                                del pix
                                v_data = _call_openai_vision_einvoice("page1.png", png_bytes)
                                if v_data:
                                    merged = _merge_ppocr_and_vlm(spatial, v_data)
                                    return (
                                        merged,
                                        "paddleocr_plus_vision",
                                        "扫描版 PDF 已完成 PP-OCR + VLM 门控融合识别，请核对后生成凭证",
                                    )
                    except Exception as v_exc:
                        logger.debug("扫描 PDF VLM 融合回落离线结果: %s", v_exc)
                    finally:
                        shrink_pymupdf_store()
                pct = int(round(float(spatial.get("ocr_confidence") or 0.0) * 100))
                engine_lbl = spatial.get("ocr_engine") or "PaddleOCR"
                return (
                    spatial,
                    "paddleocr_pdf_scan",
                    f"扫描版 PDF 已通过 {engine_lbl} 自动离线识别（置信度 {pct}%）",
                )
        except Exception as exc:
            logger.warning("扫描版 PDF 离线 OCR 失败，降级为待补录模板: %s", exc)

    if full_text:
        return _parse_chinese_invoice_text(full_text), "pdf_parser", "数电票 PDF 解析完成，请核对补充缺失字段"

    return (
        {
            "invoice_no": "",
            "invoice_code": "",
            "invoice_date": date.today().isoformat(),
            "seller_name": "",
            "seller_tax_no": "",
            "buyer_name": "",
            "buyer_tax_no": "",
            "total_amount": 0.0,
            "tax_amount": 0.0,
            "total_with_tax": 0.0,
            "invoice_category": "电子发票（扫描件 PDF）",
            "deductible_tax": False,
            "items": [],
            "remark": "该 PDF 为纯图片扫描件，请手动补录关键字段后生成凭证",
            "needs_manual_fill": True,
            "ocr_warnings": ["未从扫描 PDF 提取到有效文字，请手动核对补充"],
        },
        "pdf_scan_template",
        "PDF 为扫描图片件，请补充关键字段后一键生成凭证",
    )


def _validate_ofd_member_name(raw_name: str) -> str:
    """校验 OFD 压缩包条目路径合法性，彻底阻断 Zip-Slip 路径穿越、绝对路径与驱动器前缀。"""
    if not raw_name or "\x00" in raw_name:
        raise ValueError("OFD 压缩包包含非法空字节路径条目")
    norm = raw_name.replace("\\", "/")
    if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
        raise ValueError("OFD 压缩包禁止包含绝对路径条目")
    parts = [seg for seg in norm.split("/") if seg]
    if any(seg == ".." for seg in parts):
        raise ValueError("OFD 压缩包禁止包含上级目录穿越路径（Zip-Slip）")
    return norm


def _read_ofd_member_bounded(zf: zipfile.ZipFile, info: zipfile.ZipInfo, max_bytes: int) -> bytes:
    """以有界流式方式读取 OFD 压缩包内单个成员，防御伪造 ZIP 头部解压体积的炸弹攻击。"""
    cap = max(1, int(max_bytes))
    with zf.open(info, "r") as stream:
        data = stream.read(cap + 1)
    if len(data) > cap:
        raise ValueError("OFD 文件实际解压体积超过安全限制")
    return data


def _parse_einvoice_ofd_bytes(content: bytes) -> dict:
    """使用纯标准库 zipfile + 防 XXE / 防 Zip-Slip / 防解压炸弹校验解析数电票 OFD。"""
    if not content.startswith(b"PK\x03\x04"):
        raise ValueError("上传文件不是有效的 OFD 压缩包格式")
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            infos = zf.infolist()
            if not infos or len(infos) > _MAX_OFD_MEMBERS:
                raise ValueError("OFD 文件结构异常")
            total_uncomp = sum(max(0, int(info.file_size)) for info in infos)
            if total_uncomp > _MAX_OFD_UNCOMPRESSED:
                raise ValueError("OFD 文件解压体积超过安全限制")

            names: list[str] = []
            info_map: dict[str, zipfile.ZipInfo] = {}
            for info in infos:
                norm_name = _validate_ofd_member_name(info.filename)
                names.append(norm_name)
                info_map[norm_name] = info

            remaining_budget = _MAX_OFD_UNCOMPRESSED

            # 1) 优先查找数电票 OFD 内嵌的原始发票 XML（Attachs/*.xml 或 original_invoice.xml）
            attach_xmls = [
                n for n in names
                if n.lower().endswith(".xml")
                and ("attach" in n.lower() or "invoice" in n.lower())
                and not n.lower().endswith("attachments.xml")
            ]
            attach_best: Optional[dict] = None
            for ax in attach_xmls:
                raw_ax = _read_ofd_member_bounded(zf, info_map[ax], min(_MAX_EINVOICE_BYTES, remaining_budget))
                remaining_budget -= len(raw_ax)
                try:
                    root = _safe_parse_xml(raw_ax, f"OFD 附件 {ax}")
                    parsed = _parse_einvoice_xml_root(root)
                    if parsed.get("invoice_no") and parsed.get("total_with_tax", 0) > 0:
                        return parsed
                    if attach_best is None and (parsed.get("invoice_no") or parsed.get("total_with_tax", 0) > 0):
                        attach_best = parsed
                except ValueError as exc:
                    msg = str(exc)
                    if any(k in msg for k in ("DTD", "实体", "安全限制", "上限", "穿越")):
                        raise
                    continue
                except Exception:
                    continue

            # 2) 解析 OFD 页面 Content.xml 文本对象坐标并按行/列还原阅读顺序（并在附件不完整时合并补齐）
            content_xmls = sorted(
                n for n in names
                if n.lower().endswith(".xml") and ("/pages/" in n.lower() or "content.xml" in n.lower())
            )
            if not content_xmls:
                if attach_best is not None:
                    return attach_best
                raise ValueError("OFD 文件中未找到可解析的页面内容")

            spans: list[tuple[float, float, str]] = []
            for cx in content_xmls[:10]:
                raw_cx = _read_ofd_member_bounded(zf, info_map[cx], min(_MAX_EINVOICE_BYTES, remaining_budget))
                remaining_budget -= len(raw_cx)
                root = _safe_parse_xml(raw_cx, f"OFD 页面 {cx}")
                for elem in root.iter():
                    if _local_tag(elem.tag).lower() == "textobject":
                        boundary = (elem.attrib.get("Boundary") or "0 0 0 0").split()
                        try:
                            bx = float(boundary[0]) if len(boundary) >= 1 else 0.0
                            by = float(boundary[1]) if len(boundary) >= 2 else 0.0
                        except ValueError:
                            bx, by = 0.0, 0.0
                        pieces = []
                        for child in elem.iter():
                            if _local_tag(child.tag).lower() == "textcode" and child.text:
                                pieces.append(child.text)
                        txt = "".join(pieces).strip()
                        if txt:
                            spans.append((by, bx, txt))

            # 按 Y 坐标聚类分行（同一行容差 3.0mm），行内按 X 坐标升序拼接
            spans.sort(key=lambda item: (item[0], item[1]))
            lines: list[list[tuple[float, str]]] = []
            last_y: Optional[float] = None
            for y, x, txt in spans:
                if last_y is None or abs(y - last_y) > 3.0:
                    lines.append([(x, txt)])
                    last_y = y
                else:
                    lines[-1].append((x, txt))
            reconstructed = "\n".join(
                " ".join(t for _, t in sorted(row, key=lambda r: r[0]))
                for row in lines
            )
            content_parsed = _parse_chinese_invoice_text(reconstructed)
            if attach_best is None:
                return content_parsed

            merged = dict(content_parsed)
            for str_key in (
                "invoice_no", "invoice_code", "invoice_date",
                "seller_name", "seller_tax_no", "buyer_name", "buyer_tax_no",
                "invoice_category", "remark",
            ):
                if attach_best.get(str_key):
                    merged[str_key] = attach_best[str_key]
            for num_key in ("total_amount", "tax_amount", "total_with_tax"):
                if float(attach_best.get(num_key) or 0) > 0:
                    merged[num_key] = float(attach_best[num_key])
            if attach_best.get("items"):
                merged["items"] = attach_best["items"]
            if merged.get("total_with_tax", 0) <= 0 and merged.get("total_amount", 0) > 0:
                merged["total_with_tax"] = round(merged["total_amount"] + merged.get("tax_amount", 0), 2)
            elif merged.get("total_amount", 0) <= 0 and merged.get("total_with_tax", 0) > 0:
                merged["total_amount"] = round(max(merged["total_with_tax"] - merged.get("tax_amount", 0), 0.0), 2)
            merged["deductible_tax"] = bool(attach_best.get("deductible_tax") or content_parsed.get("deductible_tax"))
            return merged
    except ValueError:
        raise
    except zipfile.BadZipFile as exc:
        raise ValueError("OFD 文件压缩结构损坏，无法打开") from exc


def _call_openai_vision_einvoice(filename: str, content: bytes) -> Optional[dict]:
    """经现代 VLM 门控网关调用多模态视觉模型（支持 NIVO_PADDLEOCR_VL_URL、OpenAI/Qwen-VL 与 Anthropic）。"""
    if not llm_service.is_vlm_configured():
        return None
    ext = os.path.splitext(filename or "")[1].lower()
    mime = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".bmp": "image/bmp",
    }.get(ext, "image/jpeg")
    prompt = "请识别这张中国增值税/数电发票图片，看不清的字段留空或 0，严禁编造数字。"
    schema_hint = (
        '{"invoice_no":"","invoice_code":"","invoice_date":"YYYY-MM-DD","seller_name":"","seller_tax_no":"",'
        '"buyer_name":"","buyer_tax_no":"","total_amount":0.0,"tax_amount":0.0,"total_with_tax":0.0,'
        '"invoice_category":"","remark":""}'
    )
    parsed_json = llm_service.vision_extract_json(content, prompt, schema_hint, mime_type=mime)
    if not isinstance(parsed_json, dict) or not parsed_json:
        return None
    is_sp = "专用" in str(parsed_json.get("invoice_category") or "")
    return {
        "invoice_no": re.sub(r"[^A-Za-z0-9-]", "", str(parsed_json.get("invoice_no") or "")).upper(),
        "invoice_code": re.sub(r"[^A-Za-z0-9]", "", str(parsed_json.get("invoice_code") or "")),
        "invoice_date": _normalize_date(str(parsed_json.get("invoice_date") or "")),
        "seller_name": str(parsed_json.get("seller_name") or "").strip(),
        "seller_tax_no": str(parsed_json.get("seller_tax_no") or "").strip().upper(),
        "buyer_name": str(parsed_json.get("buyer_name") or "").strip(),
        "buyer_tax_no": str(parsed_json.get("buyer_tax_no") or "").strip().upper(),
        "total_amount": _money_float(parsed_json.get("total_amount")),
        "tax_amount": _money_float(parsed_json.get("tax_amount")),
        "total_with_tax": _money_float(parsed_json.get("total_with_tax")),
        "invoice_category": str(parsed_json.get("invoice_category") or "电子发票（照片识别）"),
        "deductible_tax": is_sp,
        "items": [],
        "remark": str(parsed_json.get("remark") or "").strip(),
    }


def _should_trigger_vlm_fusion(offline_parsed: dict) -> bool:
    """按 PP-ChatOCRv4 置信度门控策略判断是否需要触发二次 VLM 视觉融合（>=0.85 秒级零 Token 直出）。"""
    vision_mode = (os.getenv("NIVO_OCR_VISION_FALLBACK") or "low_conf").strip().lower()
    if vision_mode == "never" or not llm_service.is_vlm_configured():
        return False
    if vision_mode == "always":
        return True
    avg_conf = float(offline_parsed.get("ocr_confidence") or 0.0)
    if offline_parsed.get("needs_manual_fill") or avg_conf < _VLM_FUSION_CONF_THRESHOLD:
        return True
    fc = offline_parsed.get("field_confidences") or {}
    for key_field in ("invoice_no", "invoice_date", "seller_name", "total_amount", "total_with_tax"):
        if key_field not in fc or float(fc.get(key_field) or 0.0) < _VLM_FUSION_CONF_THRESHOLD:
            return True
    return False


def _merge_ppocr_and_vlm(offline_parsed: dict, vision_data: dict) -> dict:
    """按字段置信度门控择优融合离线 PP-OCR 与 VLM 识别结果，高置信 PP-OCR 保留、低置信/缺失字段由 VLM 补强。"""
    merged = dict(offline_parsed)
    fc = dict(merged.get("field_confidences") or {})
    for k in (
        "invoice_no", "invoice_code", "invoice_date",
        "seller_name", "seller_tax_no", "buyer_name", "buyer_tax_no",
        "invoice_category", "remark",
    ):
        if vision_data.get(k) and (
            not merged.get(k) or float(fc.get(k, 0.0)) < _VLM_FUSION_CONF_THRESHOLD
        ):
            merged[k] = vision_data[k]
            fc[k] = max(float(fc.get(k, 0.0)), 0.90)
    for nk in ("total_amount", "tax_amount", "total_with_tax"):
        if vision_data.get(nk, 0) > 0 and (
            merged.get(nk, 0) <= 0 or float(fc.get(nk, 0.0)) < _VLM_FUSION_CONF_THRESHOLD
        ):
            merged[nk] = vision_data[nk]
            fc[nk] = max(float(fc.get(nk, 0.0)), 0.90)
    if merged.get("total_with_tax", 0) <= 0 and merged.get("total_amount", 0) > 0:
        merged["total_with_tax"] = round(merged["total_amount"] + merged.get("tax_amount", 0), 2)
    elif merged.get("total_amount", 0) <= 0 and merged.get("total_with_tax", 0) > 0:
        merged["total_amount"] = round(max(merged["total_with_tax"] - merged.get("tax_amount", 0), 0.0), 2)
    merged["field_confidences"] = fc
    merged["ocr_confidence"] = round(
        max(float(merged.get("ocr_confidence") or 0.0), sum(fc.values()) / max(1, len(fc))),
        4,
    )
    merged["needs_manual_fill"] = bool(not merged.get("invoice_no") or merged.get("total_with_tax", 0) <= 0)
    merged["ocr_fusion_source"] = "ppocr_vlm_fusion"
    merged["vlm_fusion_triggered"] = True
    return merged


def _parse_einvoice_image_bytes(filename: str, content: bytes) -> tuple[dict, str, str]:
    """识别拍照/扫描发票图片：优先离线 PaddleOCR（>=0.85 零 Token 直出），<0.85 时门控触发 VLM 融合。"""
    offline_parsed: Optional[dict] = None

    # 1) 优先执行本地离线 PaddleOCR（PP-OCRv4 ONNX）+ 2D 空间版面抽取（0 外部 API Key）
    if is_ocr_available():
        try:
            ocr_res = run_ocr_on_image_bytes(content, auto_rotate=True)
            if ocr_res.get("available") and ocr_res.get("lines"):
                offline_parsed = extract_invoice_fields_spatial(ocr_res)
                offline_parsed["ocr_fusion_source"] = "offline_ppocr"
                offline_parsed["vlm_fusion_triggered"] = False
                if not _should_trigger_vlm_fusion(offline_parsed):
                    pct = int(round(float(offline_parsed.get("ocr_confidence") or 0.0) * 100))
                    rot = int(offline_parsed.get("rotated_angle") or 0)
                    rot_note = f"（已自动扶正 {rot}°）" if rot else ""
                    engine_lbl = offline_parsed.get("ocr_engine") or "PaddleOCR"
                    return (
                        offline_parsed,
                        "paddleocr_offline",
                        f"已通过 {engine_lbl} 离线识别完成{rot_note}（置信度 {pct}%），请核对后一键生成凭证",
                    )
        except Exception as exc:
            logger.warning("离线 PaddleOCR 识别发票图片回退: %s", exc)

    # 2) 置信度门控触发多模态 VLM 融合（仅在 <0.85 或缺失核心字段且配置 VLM/PaddleOCR-VL 时触发）
    vision_data = _call_openai_vision_einvoice(filename, content)
    if vision_data:
        if offline_parsed:
            merged = _merge_ppocr_and_vlm(offline_parsed, vision_data)
            return merged, "paddleocr_plus_vision", "已完成离线 PP-OCR + VLM 置信度门控融合复核，请确认后一键生成凭证"
        vision_data["ocr_fusion_source"] = "vlm_only"
        vision_data["vlm_fusion_triggered"] = True
        return vision_data, "openai_vision", "已通过多模态视觉引擎完成识别，请核对金额后一键生成凭证"

    if offline_parsed:
        pct = int(round(float(offline_parsed.get("ocr_confidence") or 0.0) * 100))
        engine_lbl = offline_parsed.get("ocr_engine") or "PaddleOCR"
        return (
            offline_parsed,
            "paddleocr_offline",
            f"已通过 {engine_lbl} 离线识别（置信度 {pct}%），请复核标黄字段后一键生成凭证",
        )

    # 3) 图片模糊无文字或离线引擎被禁用时：返回结构化待补录模板（绝不伪造任何金额）
    template = {
        "invoice_no": "",
        "invoice_code": "",
        "invoice_date": date.today().isoformat(),
        "seller_name": "",
        "seller_tax_no": "",
        "buyer_name": "",
        "buyer_tax_no": "",
        "total_amount": 0.0,
        "tax_amount": 0.0,
        "total_with_tax": 0.0,
        "invoice_category": "纸质/拍照发票（待核对补录）",
        "deductible_tax": False,
        "items": [],
        "remark": "",
        "needs_manual_fill": True,
        "ocr_engine": "",
        "ocr_confidence": 0.0,
        "field_confidences": {},
        "ocr_warnings": ["未能从图片中检测到清晰发票文字，请拍摄清晰正面照或手动补填"],
        "ocr_elapsed_ms": 0.0,
        "rotated_angle": 0,
        "ocr_fusion_source": "manual_template",
        "vlm_fusion_triggered": False,
    }
    guide = (
        "已接收发票照片但未能提取到清晰文字，"
        "建议重新拍摄清晰正面照、优先上传数电票 XML/PDF/OFD 原件，或在下方直接补充发票号与金额后一键生成凭证。"
    )
    return template, "image_template", guide


def _resolve_active_account(accounts: list[dict], preferred_codes: tuple[str, ...], fallback_code: str, fallback_name: str) -> tuple[str, str]:
    """在当前账套科目表中按优先级解析实际启用的科目编码与名称（自动适配大小企业会计准则）。"""
    by_code = {str(a.get("code")): str(a.get("name") or "") for a in (accounts or [])}
    for code in preferred_codes:
        if code in by_code:
            return code, by_code[code]
    if fallback_code in by_code:
        return fallback_code, by_code[fallback_code]
    return fallback_code, fallback_name


def _suggest_accounts_for_invoice(parsed: dict, accounts: list[dict]) -> dict:
    """结合发票进/销项方向、商品服务明细与账套实际科目体系智能推荐借贷会计科目。"""
    inv_type = parsed.get("invoice_type", "input")
    if inv_type == "output":
        p_code, p_name = _resolve_active_account(accounts, ("6001", "5001"), "6001", "主营业务收入")
        s_code, s_name = _resolve_active_account(accounts, ("1122", "1002"), "1122", "应收账款")
        return {
            "primary_account_code": p_code,
            "primary_account_name": p_name,
            "settlement_account_code": s_code,
            "settlement_account_name": s_name,
        }

    # 进项发票按项目明细与摘要关键词匹配费用/存货/固定资产科目
    search_blob = " ".join([
        str(parsed.get("seller_name") or ""),
        str(parsed.get("remark") or ""),
        " ".join(str(it.get("name") or "") for it in (parsed.get("items") or [])),
    ])
    p_code, p_name = _resolve_active_account(accounts, ("6602", "5602"), "6602", "管理费用")
    for keywords, pref_codes, default_name in _EXPENSE_SUBJECT_RULES:
        if any(kw in search_blob for kw in keywords):
            p_code, p_name = _resolve_active_account(accounts, pref_codes, pref_codes[0], default_name)
            break
    s_code, s_name = _resolve_active_account(accounts, ("2202", "1002"), "2202", "应付账款")
    return {
        "primary_account_code": p_code,
        "primary_account_name": p_name,
        "settlement_account_code": s_code,
        "settlement_account_name": s_name,
    }


def _detect_invoice_direction(parsed: dict, ledger_id: Optional[int]) -> str:
    """结合当前账套企业名称与发票购/销方名称智能判定进项（input）或销项（output）。"""
    if not ledger_id:
        return "input"
    try:
        ledger = LedgerService.get_by_id(int(ledger_id)) or {}
    except Exception:
        ledger = {}
    my_names = [
        str(ledger.get("company") or "").strip(),
        str(ledger.get("name") or "").strip(),
    ]
    my_names = [n for n in my_names if len(n) >= 2 and n != "默认公司"]
    seller = str(parsed.get("seller_name") or "").strip()
    buyer = str(parsed.get("buyer_name") or "").strip()
    for my in my_names:
        if seller and (my in seller or seller in my):
            return "output"
        if buyer and (my in buyer or buyer in my):
            return "input"
    return "input"


def parse_einvoice_bytes(
    filename: str,
    content: bytes,
    *,
    ledger_id: Optional[int] = None,
    actor: Optional[dict] = None,
) -> dict:
    """解析数电票（XML / PDF / OFD / 图片）并返回结构化字段、查重结果与智能凭证分录预览（传入 `actor` 时自动扣减月度 OCR 额度）。

    Args:
        filename: 原始上传文件名（用于格式路由与展示）。
        content: 上传文件完整字节流。
        ledger_id: 可选当前账套 ID，传入后自动判定进/销项、执行账套内发票查重并按本账套科目推荐分录。
        actor: 可选当前操作者会话字典，传入后对图片/PDF 识别自动校验并扣减月度 OCR 配额。

    Returns:
        结构化解析字典，包含 `filename`、`format`、`parse_source`、`guide_message`、
        `needs_manual_fill`、`invoice_type`、`invoice_no`、`invoice_code`、`invoice_date`、
        `seller_name`、`seller_tax_no`、`buyer_name`、`buyer_tax_no`、`total_amount`、
        `tax_amount`、`total_with_tax`、`deductible_tax`、`items`、`is_duplicate`、
        `duplicate_count`、`duplicate_message`、`suggested_accounts`、`preview_entries`、
        `analysis`。
    """
    if not isinstance(content, (bytes, bytearray)) or len(content) == 0:
        raise ValueError("上传的发票文件为空，请重新选择文件")
    raw_bytes = bytes(content)
    if len(raw_bytes) > _MAX_EINVOICE_BYTES:
        raise ValueError("单个发票文件大小不能超过 20 MB")

    fname = os.path.basename(str(filename or "invoice"))
    ext = os.path.splitext(fname)[1].lower()
    if actor is not None and ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".pdf"):
        from app.services.entitlement_service import EntitlementService
        EntitlementService.consume_ocr_quota(actor, ledger_id=ledger_id)
    parse_source = ""
    guide_message = ""

    if ext == ".xml" or (not ext and raw_bytes.lstrip().startswith(b"<")):
        fmt = "xml"
        root = _safe_parse_xml(raw_bytes, f"数电票 XML ({fname})")
        parsed = _parse_einvoice_xml_root(root)
        parse_source = "xml_parser"
        guide_message = "数电票 XML 解析完成"
    elif ext == ".pdf" or (not ext and raw_bytes.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"%PDF-")):
        fmt = "pdf"
        parsed, parse_source, guide_message = _parse_einvoice_pdf_bytes(raw_bytes)
    elif ext == ".ofd":
        fmt = "ofd"
        parsed = _parse_einvoice_ofd_bytes(raw_bytes)
        parse_source = "ofd_parser"
        guide_message = "数电票 OFD 解析完成"
    elif ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
        fmt = "image"
        parsed, parse_source, guide_message = _parse_einvoice_image_bytes(fname, raw_bytes)
    else:
        raise ValueError("暂不支持该文件格式，请上传数电票 XML、PDF、OFD 或 JPG/PNG/WEBP/BMP 照片")

    parsed["invoice_type"] = _detect_invoice_direction(parsed, ledger_id)

    # 账套查重（复用 InvoiceRepository.find_duplicates）
    duplicate_count = 0
    duplicate_message = ""
    if ledger_id and parsed.get("invoice_no"):
        dups = run_async(_invoice_repo.find_duplicates(
            int(ledger_id),
            parsed["invoice_no"],
            parsed.get("invoice_code") or None,
        ))
        duplicate_count = len(dups)
        if duplicate_count > 0:
            duplicate_message = f"当前账套已存在同号发票（{parsed['invoice_no']}），批量导入时将自动跳过"

    # 红章检测与核验（图片与扫描 PDF 自动触发，XML/OFD 原文件免检）
    seal_info = {
        "has_seal": False,
        "seal_text": "",
        "seal_tax_no": "",
        "seal_verified": None,
        "seal_status": "not_applicable",
        "seal_warning": "",
        "seal_confidence": 0.0,
        "seal_bbox": None,
    }
    if fmt == "image" or parse_source == "paddleocr_pdf_scan":
        try:
            seal_info = detect_and_read_seal(
                raw_bytes,
                expected_seller=parsed.get("seller_name") or None,
                expected_tax_no=parsed.get("seller_tax_no") or None,
            )
        except Exception as exc:
            logger.debug("红章核验跳过: %s", exc)

    # 科目智能匹配（优先结合账套 Few-Shot 历史凭证学习与复杂规则，再回退默认会计准则）
    accounts = AccountService.get_all(ledger_id) if ledger_id else []
    suggested = _suggest_accounts_for_invoice(parsed, accounts)
    account_rec = {
        "debit_code": suggested["primary_account_code"] if parsed["invoice_type"] == "input" else suggested["settlement_account_code"],
        "debit_name": suggested["primary_account_name"] if parsed["invoice_type"] == "input" else suggested["settlement_account_name"],
        "credit_code": suggested["settlement_account_code"] if parsed["invoice_type"] == "input" else suggested["primary_account_code"],
        "credit_name": suggested["settlement_account_name"] if parsed["invoice_type"] == "input" else suggested["primary_account_name"],
        "tax_rate": None,
        "match_source": "default",
        "match_count": 0,
        "confidence": 0.65,
        "reason": "按中国企业会计准则默认规则推荐",
    }
    if ledger_id:
        try:
            summary_blob = " ".join([
                str(parsed.get("remark") or ""),
                " ".join(str(it.get("name") or "") for it in (parsed.get("items") or [])),
            ]).strip()
            cp_name = parsed["seller_name"] if parsed["invoice_type"] == "input" else parsed["buyer_name"]
            rec = recommend_accounts_for_document(
                int(ledger_id),
                seller_name=cp_name,
                summary=summary_blob,
                amount=float(parsed.get("total_with_tax") or 0.0),
                invoice_type=parsed["invoice_type"],
            )
            if isinstance(rec, dict) and rec.get("debit_code") and rec.get("credit_code"):
                account_rec = rec
                if rec.get("match_source") in ("rule", "history_few_shot"):
                    if parsed["invoice_type"] == "input":
                        suggested["primary_account_code"] = rec["debit_code"]
                        suggested["primary_account_name"] = rec["debit_name"]
                        suggested["settlement_account_code"] = rec["credit_code"]
                        suggested["settlement_account_name"] = rec["credit_name"]
                    else:
                        suggested["settlement_account_code"] = rec["debit_code"]
                        suggested["settlement_account_name"] = rec["debit_name"]
                        suggested["primary_account_code"] = rec["credit_code"]
                        suggested["primary_account_name"] = rec["credit_name"]
        except Exception as exc:
            logger.debug("Few-Shot 科目推荐跳过: %s", exc)

    analysis = InvoiceService.analyze_payload(parsed, duplicate_count=duplicate_count)
    preview_entries: list[dict] = []
    if parsed.get("total_amount", 0) > 0 and parsed.get("total_with_tax", 0) > 0:
        try:
            preview_entries = InvoiceService.build_voucher_entries(
                parsed,
                primary_account_code=suggested["primary_account_code"],
                primary_account_name=suggested["primary_account_name"],
                settlement_account_code=suggested["settlement_account_code"],
                settlement_account_name=suggested["settlement_account_name"],
                deductible_tax=bool(parsed.get("deductible_tax", True)),
            )
        except ValueError:
            preview_entries = []

    is_native_structured = parse_source in ("xml_parser", "pdf_parser", "ofd_parser")
    ocr_engine_name = str(parsed.get("ocr_engine") or "")
    ocr_confidence = float(parsed.get("ocr_confidence") if "ocr_confidence" in parsed else (1.0 if is_native_structured else 0.0))
    field_confidences = dict(parsed.get("field_confidences") or {})
    if is_native_structured and not field_confidences:
        for fk in ("invoice_no", "invoice_date", "seller_name", "seller_tax_no", "buyer_name", "buyer_tax_no", "total_amount", "tax_amount", "total_with_tax"):
            if parsed.get(fk):
                field_confidences[fk] = 1.0

    ocr_warnings = list(parsed.get("ocr_warnings") or [])
    if seal_info.get("seal_status") == "mismatch" and seal_info.get("seal_warning"):
        ocr_warnings.append(seal_info["seal_warning"])

    fusion_source = str(
        parsed.get("ocr_fusion_source")
        or ("native_structured" if is_native_structured else "offline_ppocr" if ocr_engine_name else "manual_template")
    )
    vlm_triggered = bool(parsed.get("vlm_fusion_triggered", False))

    return {
        "filename": fname,
        "format": fmt,
        "parse_source": parse_source,
        "guide_message": guide_message,
        "needs_manual_fill": bool(parsed.get("needs_manual_fill", False) or not parsed.get("invoice_no") or parsed.get("total_with_tax", 0) <= 0),
        "ocr_engine": ocr_engine_name,
        "ocr_confidence": round(ocr_confidence, 4),
        "field_confidences": field_confidences,
        "ocr_warnings": ocr_warnings,
        "ocr_elapsed_ms": float(parsed.get("ocr_elapsed_ms") or 0.0),
        "rotated_angle": int(parsed.get("rotated_angle") or 0),
        "ocr_fusion_source": fusion_source,
        "vlm_fusion_triggered": vlm_triggered,
        "has_seal": bool(seal_info.get("has_seal")),
        "seal_text": str(seal_info.get("seal_text") or ""),
        "seal_tax_no": str(seal_info.get("seal_tax_no") or ""),
        "seal_verified": seal_info.get("seal_verified"),
        "seal_status": str(seal_info.get("seal_status") or "not_applicable"),
        "seal_warning": str(seal_info.get("seal_warning") or ""),
        "seal_confidence": float(seal_info.get("seal_confidence") or 0.0),
        "account_recommendation": account_rec,
        "invoice_type": parsed["invoice_type"],
        "invoice_no": parsed["invoice_no"],
        "invoice_code": parsed["invoice_code"],
        "invoice_date": parsed["invoice_date"],
        "seller_name": parsed["seller_name"],
        "seller_tax_no": parsed["seller_tax_no"],
        "buyer_name": parsed["buyer_name"],
        "buyer_tax_no": parsed["buyer_tax_no"],
        "total_amount": parsed["total_amount"],
        "tax_amount": parsed["tax_amount"],
        "total_with_tax": parsed["total_with_tax"],
        "invoice_category": parsed["invoice_category"],
        "deductible_tax": bool(parsed.get("deductible_tax", True)),
        "items": parsed.get("items") or [],
        "remark": parsed.get("remark") or "",
        "is_duplicate": duplicate_count > 0,
        "duplicate_count": duplicate_count,
        "duplicate_message": duplicate_message,
        "suggested_accounts": suggested,
        "preview_entries": preview_entries,
        "analysis": analysis,
    }


def batch_import_and_generate_vouchers(
    ledger_id: int,
    items: list[dict],
    *,
    auto_post: bool = False,
    user_id: Optional[int] = None,
) -> dict:
    """批量校验并登记数电票，逐票原子生成平衡借贷凭证并建立发票关联。

    全程遵循已结账期间防篡改硬锁（目标期间已结账时不会落库孤立发票），并在结束后自动失效该账套缓存。

    Args:
        ledger_id: 目标核算账套 ID。
        items: 待导入的发票字典列表（兼容 `parse_einvoice_bytes` 返回结构及前端编辑后的字段）。
        auto_post: 是否直接过账（False 为生成草稿凭证，True 为原子直接过账并写工作流记录）。
        user_id: 可选操作人用户 ID。

    Returns:
        精确汇总结果字典：`{total, created_invoices, created_vouchers, skipped_duplicates, errors, results}`。
    """
    lid = int(ledger_id)
    item_list = list(items or [])
    accounts = AccountService.get_all(lid) or []
    summary = {
        "total": len(item_list),
        "created_invoices": 0,
        "created_vouchers": 0,
        "skipped_duplicates": 0,
        "errors": [],
        "results": [],
    }

    for idx, raw_item in enumerate(item_list, 1):
        inv_no = str(raw_item.get("invoice_no") or "").strip().upper()
        try:
            inv_type = str(raw_item.get("invoice_type") or "input").strip().lower()
            if inv_type not in ("input", "output"):
                inv_type = "input"
            inv_date = _normalize_date(str(raw_item.get("invoice_date") or ""))
            net_amt = _money_float(raw_item.get("total_amount"))
            tax_amt = _money_float(raw_item.get("tax_amount"))
            gross_amt = _money_float(raw_item.get("total_with_tax"))
            if gross_amt <= 0 and net_amt > 0:
                gross_amt = round(net_amt + tax_amt, 2)
            elif net_amt <= 0 and gross_amt > 0:
                net_amt = round(max(gross_amt - tax_amt, 0.0), 2)

            payload = {
                "invoice_type": inv_type,
                "invoice_no": inv_no,
                "invoice_code": str(raw_item.get("invoice_code") or "").strip(),
                "invoice_date": inv_date,
                "seller_name": str(raw_item.get("seller_name") or "").strip(),
                "seller_tax_no": str(raw_item.get("seller_tax_no") or "").strip().upper(),
                "buyer_name": str(raw_item.get("buyer_name") or "").strip(),
                "buyer_tax_no": str(raw_item.get("buyer_tax_no") or "").strip().upper(),
                "total_amount": net_amt,
                "tax_amount": tax_amt,
                "total_with_tax": gross_amt,
                "remark": str(raw_item.get("remark") or "").strip(),
            }

            if not inv_no:
                raise ValueError(f"第 {idx} 张发票缺少发票号码")

            # 1) 防重检查：同账套同号自动跳过
            dups = run_async(_invoice_repo.find_duplicates(lid, inv_no, payload.get("invoice_code") or None))
            if dups:
                summary["skipped_duplicates"] += 1
                summary["results"].append({
                    "index": idx,
                    "invoice_no": inv_no,
                    "status": "skipped_duplicate",
                    "message": f"发票 {inv_no} 已存在，已自动跳过防重",
                })
                continue

            # 2) 合规校验与分录拼装
            analysis = InvoiceService.analyze_payload(payload, duplicate_count=0)
            blocking = [it["message"] for it in analysis["issues"] if it["severity"] == "high"]
            if blocking:
                raise ValueError("；".join(blocking))

            suggested = raw_item.get("suggested_accounts") or _suggest_accounts_for_invoice(
                {**payload, "items": raw_item.get("items") or []},
                accounts,
            )
            p_code = raw_item.get("primary_account_code") or suggested.get("primary_account_code")
            p_name = raw_item.get("primary_account_name") or suggested.get("primary_account_name")
            s_code = raw_item.get("settlement_account_code") or suggested.get("settlement_account_code")
            s_name = raw_item.get("settlement_account_name") or suggested.get("settlement_account_name")
            deductible = bool(raw_item.get("deductible_tax", True))

            entries = InvoiceService.build_voucher_entries(
                payload,
                primary_account_code=p_code,
                primary_account_name=p_name,
                settlement_account_code=s_code,
                settlement_account_name=s_name,
                deductible_tax=deductible,
            )

            type_label = "进项" if inv_type == "input" else "销项"
            cp_name = payload["seller_name"] if inv_type == "input" else payload["buyer_name"]
            desc = f"{type_label}数电票 {inv_no}" + (f" - {cp_name}" if cp_name else "")

            # 3) 单事务原子完成：校验期间未结账 + 落库发票 + 生成凭证 + 建立关联（防半成功孤立发票）
            res_pair = run_async_write(
                _invoice_repo.create_invoice_and_voucher_atomic(
                    ledger_id=lid,
                    invoice_payload=payload,
                    voucher_date=inv_date,
                    description=desc,
                    entries=entries,
                    voucher_status="posted" if auto_post else "draft",
                    user_id=user_id,
                ),
                ledger_id=lid,
            )
            summary["created_invoices"] += 1
            summary["created_vouchers"] += 1
            summary["results"].append({
                "index": idx,
                "invoice_no": inv_no,
                "invoice_id": res_pair["invoice_id"],
                "voucher_no": res_pair["voucher_no"],
                "voucher_status": res_pair["voucher_status"],
                "status": "created",
                "message": f"已生成凭证 {res_pair['voucher_no']}",
            })
        except Exception as exc:
            err_msg = friendly_error(exc, f"处理第 {idx} 张发票", logger_obj=logger)
            summary["errors"].append({"index": idx, "invoice_no": inv_no, "error": err_msg})
            summary["results"].append({
                "index": idx,
                "invoice_no": inv_no,
                "status": "error",
                "message": err_msg,
            })

    if summary["created_invoices"] > 0 or summary["created_vouchers"] > 0:
        invalidate_ledger_cache(lid)
        invalidate_learned_memory(lid)
    return summary


_RECEIPT_DEDUP_LOCK = threading.Lock()
_RECEIPT_DEDUP_CACHE: dict[tuple, tuple[float, dict]] = {}
_RECEIPT_DEDUP_TTL_SECONDS = 5.0


def _receipt_db_scope() -> str:
    """获取当前活动数据库引擎标识，防止测试库与生产库共享回单防重缓存。"""
    try:
        from app.models import base as _models_base
        return f"{id(_models_base.engine)}:{_models_base.engine.url}"
    except Exception:
        return "default"


def create_voucher_from_receipt(
    ledger_id: int,
    receipt_data: dict,
    *,
    auto_post: bool = False,
    user_id: Optional[int] = None,
    idempotency_key: Optional[str] = None,
) -> dict:
    """将银行回单或差旅报销小票 OCR 识别结果一键生成平衡记账凭证（遵循结账期硬锁并具备 5 秒防连点去重）。"""
    lid = int(ledger_id)
    amount = _money_float(receipt_data.get("amount"))
    if amount <= 0:
        raise ValueError("回单/小票金额必须大于 0")
    tx_date = _normalize_date(str(receipt_data.get("transaction_date") or ""))
    summary_text = str(receipt_data.get("summary") or receipt_data.get("receipt_type_label") or "回单报销入账").strip()[:120]
    suggested = receipt_data.get("suggested_accounts") or {}
    debit_code = str(receipt_data.get("debit_account_code") or suggested.get("debit_account_code") or "6602").strip()
    debit_name = str(receipt_data.get("debit_account_name") or suggested.get("debit_account_name") or "管理费用").strip()
    credit_code = str(receipt_data.get("credit_account_code") or suggested.get("credit_account_code") or "1002").strip()
    credit_name = str(receipt_data.get("credit_account_name") or suggested.get("credit_account_name") or "银行存款").strip()

    fp_raw = json.dumps(
        [tx_date, summary_text, debit_code, credit_code, amount, bool(auto_post), str(receipt_data.get("reference_no") or "")],
        ensure_ascii=False,
    )
    fp = str(idempotency_key or "").strip() or hashlib.sha256(fp_raw.encode("utf-8")).hexdigest()[:24]
    dedup_key = (_receipt_db_scope(), lid, fp)

    with _RECEIPT_DEDUP_LOCK:
        now = time.monotonic()
        expired = [k for k, (exp, _) in _RECEIPT_DEDUP_CACHE.items() if exp <= now]
        for k in expired:
            _RECEIPT_DEDUP_CACHE.pop(k, None)
        cached = _RECEIPT_DEDUP_CACHE.get(dedup_key)
        if cached is not None and cached[0] > now:
            return {**cached[1], "deduplicated": True}

        entries = [
            {"account_code": debit_code, "account_name": debit_name, "debit": amount, "credit": 0.0, "summary": summary_text},
            {"account_code": credit_code, "account_name": credit_name, "debit": 0.0, "credit": amount, "summary": summary_text},
        ]
        voucher = VoucherService.create(
            lid,
            tx_date,
            summary_text,
            entries,
            status="posted" if auto_post else "draft",
            user_id=user_id,
        )
        invalidate_ledger_cache(lid)
        invalidate_learned_memory(lid)
        vno = voucher.voucher_no if hasattr(voucher, "voucher_no") else str(voucher)
        vid = voucher.id if hasattr(voucher, "id") else None
        vstatus = voucher.status if hasattr(voucher, "status") else ("posted" if auto_post else "draft")
        res = {
            "voucher_id": vid,
            "voucher_no": vno,
            "voucher_status": vstatus,
            "amount": amount,
            "date": tx_date,
            "summary": summary_text,
            "deduplicated": False,
        }
        _RECEIPT_DEDUP_CACHE[dedup_key] = (time.monotonic() + _RECEIPT_DEDUP_TTL_SECONDS, res)
        return res


__all__ = [
    "parse_einvoice_bytes",
    "batch_import_and_generate_vouchers",
    "parse_receipt_bytes",
    "create_voucher_from_receipt",
    "detect_and_read_seal",
    "extract_bank_statement_table",
    "doc_to_markdown",
]
