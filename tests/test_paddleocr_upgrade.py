"""Nivo V2.1 PaddleOCR 离线中文 OCR 引擎与财务票据二维空间抽取全量测试套件。

全程在隔离 `%TEMP%` SQLite 数据库运行（绝不触碰 `finance_v2.db`），且显式清空
`OPENAI_API_KEY` 证明 0 外部云端密钥即可开箱完成高精度离线中文票据识别：
1. Apache-2.0 许可留存、懒加载单例与 `sorted_boxes` 二维视觉行聚排；
2. 真实合成中国数电票 PNG/JPG 离线推理 + 2D Spatial KIE 精准抽取 + 一键生成平衡凭证及 `InvoiceVoucher` 关联；
3. 旋转 90° 歪斜发票照片自动方向检测纠偏与高精度字段还原；
4. 无文字层纯图片扫描版 PDF 自动光栅化送检离线 PaddleOCR 识别；
5. 银行电子回单 PNG 离线 OCR 解析与一键生成平衡凭证草稿；
6. 连续 10 次离线推理稳定性与 `NIVO_OCR_BACKEND=disabled` 安全零伪造降级。
"""
from __future__ import annotations

import io
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as rl_canvas

from app.services import InvoiceService
from app.services.einvoice_parser import (
    batch_import_and_generate_vouchers,
    create_voucher_from_receipt,
    parse_einvoice_bytes,
    parse_receipt_bytes,
)
from app.services.ocr_engine import (
    get_ocr_backend_info,
    group_lines_into_visual_rows,
    is_ocr_available,
    run_ocr_on_image_bytes,
    sorted_boxes,
)
from tests.test_cross_form_burnin import IsolatedBurnInTestCase

_ROOT = Path(__file__).resolve().parent.parent
_FONT_PATH = _ROOT / "app" / "assets" / "fonts" / "LXGWNeoXiHeiPlus.ttf"


def _load_cn_font(size: int) -> ImageFont.FreeTypeFont:
    """加载仓库内嵌开源中文字体 LXGWNeoXiHeiPlus.ttf 用于动态合成真实票据测试图。"""
    return ImageFont.truetype(str(_FONT_PATH), size=size)


def _render_vat_invoice_pil(
    invoice_no: str = "26312000000886655443",
    issue_date: str = "2026年05月12日",
    buyer_name: str = "烧机科技有限公司",
    buyer_tax: str = "91310101MA1K112233",
    seller_name: str = "上海星河云计算有限公司",
    seller_tax: str = "91310115MA1K998877",
    net_amount: str = "10000.00",
    tax_amount: str = "600.00",
    gross_amount: str = "10600.00",
) -> Image.Image:
    """使用 Pillow 动态绘制逼真的国家税务总局全电/数电增值税专用发票位图（左右双栏购销方版面）。"""
    w, h = 1480, 920
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    f_title = _load_cn_font(40)
    f_hdr = _load_cn_font(26)
    f_body = _load_cn_font(25)
    f_bold = _load_cn_font(28)

    ink = (22, 28, 40)
    border = (180, 60, 50)

    # 标题与双红线
    draw.text((430, 32), "电子发票（增值税专用发票）", fill=border, font=f_title)
    draw.line([(420, 86), (960, 86)], fill=border, width=3)
    draw.line([(420, 93), (960, 93)], fill=border, width=1)

    # 右上角发票号码与开票日期
    draw.text((1000, 34), f"发票号码：{invoice_no}", fill=ink, font=f_hdr)
    draw.text((1000, 74), f"开票日期：{issue_date}", fill=ink, font=f_hdr)

    # 主外框
    draw.rectangle([(40, 128), (1440, 860)], outline=border, width=2)

    # 上栏：左右并排 购买方信息 | 销售方信息（全电票核心空间分区考验）
    draw.line([(40, 290), (1440, 290)], fill=border, width=2)
    draw.line([(740, 128), (740, 290)], fill=border, width=2)

    draw.text((64, 146), "购买方信息", fill=border, font=f_bold)
    draw.text((64, 192), f"名称：{buyer_name}", fill=ink, font=f_body)
    draw.text((64, 236), f"统一社会信用代码/纳税人识别号：{buyer_tax}", fill=ink, font=f_body)

    draw.text((764, 146), "销售方信息", fill=border, font=f_bold)
    draw.text((764, 192), f"名称：{seller_name}", fill=ink, font=f_body)
    draw.text((764, 236), f"统一社会信用代码/纳税人识别号：{seller_tax}", fill=ink, font=f_body)

    # 中部：货物与服务明细表
    draw.line([(40, 346), (1440, 346)], fill=border, width=1)
    draw.text((70, 306), "项目名称", fill=border, font=f_body)
    draw.text((620, 306), "规格型号", fill=border, font=f_body)
    draw.text((810, 306), "数量", fill=border, font=f_body)
    draw.text((950, 306), "金额", fill=border, font=f_body)
    draw.text((1140, 306), "税率", fill=border, font=f_body)
    draw.text((1260, 306), "税额", fill=border, font=f_body)

    draw.text((70, 376), "*信息技术服务*云主机托管年费", fill=ink, font=f_body)
    draw.text((620, 376), "标准版", fill=ink, font=f_body)
    draw.text((820, 376), "1", fill=ink, font=f_body)
    draw.text((940, 376), net_amount, fill=ink, font=f_body)
    draw.text((1145, 376), "6%", fill=ink, font=f_body)
    draw.text((1260, 376), tax_amount, fill=ink, font=f_body)

    # 合计行
    draw.line([(40, 560), (1440, 560)], fill=border, width=1)
    draw.text((70, 580), "合 计", fill=border, font=f_bold)
    draw.text((920, 580), f"¥{net_amount}", fill=ink, font=f_bold)
    draw.text((1240, 580), f"¥{tax_amount}", fill=ink, font=f_bold)

    # 价税合计行
    draw.line([(40, 640), (1440, 640)], fill=border, width=2)
    draw.text((70, 665), "价税合计（大写）", fill=border, font=f_bold)
    draw.text((340, 665), "壹万零陆佰圆整", fill=ink, font=f_bold)
    draw.text((960, 665), f"（小写）¥{gross_amount}", fill=ink, font=f_bold)

    # 备注栏
    draw.line([(40, 725), (1440, 725)], fill=border, width=2)
    draw.text((70, 755), "备 注：2026年度云服务器托管与运维服务费", fill=ink, font=f_body)
    draw.text((70, 810), "开票人：张敏", fill=ink, font=f_body)
    return img


def _pil_to_bytes(img: Image.Image, fmt: str = "PNG") -> bytes:
    """将 PIL 图像编码为指定格式（PNG/JPEG）的内存字节流。"""
    buf = io.BytesIO()
    save_kwargs = {"quality": 92} if fmt.upper() == "JPEG" else {}
    img.save(buf, format=fmt.upper(), **save_kwargs)
    return buf.getvalue()


def _render_scanned_image_only_pdf(pil_img: Image.Image) -> bytes:
    """生成不含任何 PDF 文字层的纯图像扫描件 PDF 字节流（验证扫描 PDF 自动光栅化 OCR）。"""
    buf = io.BytesIO()
    page_w, page_h = A4
    c = rl_canvas.Canvas(buf, pagesize=A4)
    img_buf = io.BytesIO(_pil_to_bytes(pil_img, "PNG"))
    margin = 28
    draw_w = page_w - margin * 2
    draw_h = draw_w * (pil_img.height / pil_img.width)
    c.drawImage(ImageReader(img_buf), margin, page_h - margin - draw_h, width=draw_w, height=draw_h)
    c.showPage()
    c.save()
    return buf.getvalue()


def _render_bank_slip_pil() -> Image.Image:
    """动态合成真实中文银行电子转账回单 PNG 图像（测试回单解析与借贷凭证建议）。"""
    w, h = 1280, 760
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    f_title = _load_cn_font(36)
    f_body = _load_cn_font(26)
    ink = (25, 32, 48)
    accent = (185, 35, 35)

    draw.rectangle([(36, 36), (1244, 724)], outline=accent, width=2)
    draw.text((400, 62), "中国工商银行电子回单", fill=accent, font=f_title)
    draw.line([(80, 122), (1200, 122)], fill=accent, width=2)

    rows = [
        ("回单编号：ICBC20260515000882", "交易日期：2026年05月15日"),
        ("付款人户名：烧机科技有限公司", "付款账号：1001 **** 8821"),
        ("收款人户名：北京云算软件股份有限公司", "收款账号：1100 **** 6639"),
        ("交易金额：¥4500.00", "金额大写：肆仟伍佰圆整"),
        ("用途：支付年度财务软件服务费", "交易状态：入账成功"),
    ]
    y = 160
    for left_txt, right_txt in rows:
        draw.text((76, y), left_txt, fill=ink, font=f_body)
        draw.text((690, y), right_txt, fill=ink, font=f_body)
        draw.line([(60, y + 54), (1220, y + 54)], fill=(220, 224, 232), width=1)
        y += 96
    return img


class PaddleOcrUpgradeTests(IsolatedBurnInTestCase):
    """PaddleOCR 离线中文 OCR 集成与端到端生凭证测试（严格隔离临时库）。"""

    def setUp(self):
        """初始化隔离测试账套并准备空白 OPENAI_API_KEY 环境。"""
        super().setUp()
        self.lid = self._bootstrap_ledger("PaddleOCR测试账套")

    def test_01_license_sorted_boxes_and_backend_info(self):
        """验证 Apache-2.0 许可留存、sorted_boxes 行聚排算法与离线引擎元数据。"""
        lic_path = _ROOT / "docs" / "licenses" / "Apache-2.0-PaddleOCR.txt"
        self.assertTrue(lic_path.is_file(), "必须保留上游 PaddleOCR Apache-2.0 许可证文件")
        lic_txt = lic_path.read_text(encoding="utf-8")
        self.assertIn("Apache License", lic_txt)
        self.assertIn("PaddlePaddle Authors", lic_txt)

        self.assertTrue(is_ocr_available(), "本机 Python 3.11 环境应具备可用离线 PaddleOCR 推理栈")
        info = get_ocr_backend_info()
        self.assertTrue(info["available"])
        self.assertIn("PaddleOCR", info["engine_name"])

        # 验证打乱顺序的 2D 框经 sorted_boxes 与视觉行聚排后严格按上->下、左->右还原
        shuffled = [
            {"box": [[300, 52], [420, 52], [420, 74], [300, 74]], "text": "右二", "score": 0.99, "x_min": 300, "y_min": 52, "x_max": 420, "y_max": 74, "cx": 360, "cy": 63, "w": 120, "h": 22},
            {"box": [[40, 50], [160, 50], [160, 72], [40, 72]], "text": "左二", "score": 0.98, "x_min": 40, "y_min": 50, "x_max": 160, "y_max": 72, "cx": 100, "cy": 61, "w": 120, "h": 22},
            {"box": [[280, 12], [400, 12], [400, 34], [280, 34]], "text": "右一", "score": 0.97, "x_min": 280, "y_min": 12, "x_max": 400, "y_max": 34, "cx": 340, "cy": 23, "w": 120, "h": 22},
            {"box": [[30, 10], [150, 10], [150, 32], [30, 32]], "text": "左一", "score": 0.99, "x_min": 30, "y_min": 10, "x_max": 150, "y_max": 32, "cx": 90, "cy": 21, "w": 120, "h": 22},
        ]
        ordered = sorted_boxes(shuffled)
        self.assertEqual([x["text"] for x in ordered], ["左一", "右一", "左二", "右二"])
        rows = group_lines_into_visual_rows(shuffled)
        self.assertEqual(len(rows), 2)
        self.assertEqual([[t["text"] for t in r] for r in rows], [["左一", "右一"], ["左二", "右二"]])

    def test_02_offline_invoice_png_jpg_spatial_kie_and_voucher(self):
        """实测无 API Key 离线识别合成增值税发票 PNG/JPG、2D 购销分区抽取及一键生凭证。"""
        inv_img = _render_vat_invoice_pil()
        png_bytes = _pil_to_bytes(inv_img, "PNG")
        jpg_bytes = _pil_to_bytes(inv_img, "JPEG")
        inv_img.close()

        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=False):
            parsed_png = parse_einvoice_bytes("vat_invoice.png", png_bytes, ledger_id=self.lid)
            parsed_jpg = parse_einvoice_bytes("vat_invoice.jpg", jpg_bytes, ledger_id=self.lid)

        for label, parsed in (("PNG", parsed_png), ("JPG", parsed_jpg)):
            self.assertEqual(parsed["format"], "image", label)
            self.assertEqual(parsed["parse_source"], "paddleocr_offline", label)
            self.assertIn("PaddleOCR", parsed["ocr_engine"], label)
            self.assertGreaterEqual(parsed["ocr_confidence"], 0.85, f"{label} 置信度偏低: {parsed['ocr_confidence']}")
            self.assertEqual(parsed["rotated_angle"], 0, label)
            self.assertFalse(parsed["needs_manual_fill"], f"{label} 不应退化为手动补填: {parsed}")
            self.assertEqual(parsed["invoice_no"], "26312000000886655443", label)
            self.assertEqual(parsed["invoice_date"], "2026-05-12", label)
            self.assertIn("上海星河云计算", parsed["seller_name"], label)
            self.assertEqual(parsed["seller_tax_no"], "91310115MA1K998877", label)
            self.assertIn("烧机科技", parsed["buyer_name"], label)
            self.assertEqual(parsed["buyer_tax_no"], "91310101MA1K112233", label)
            self.assertAlmostEqual(parsed["total_amount"], 10000.00, places=2, msg=label)
            self.assertAlmostEqual(parsed["tax_amount"], 600.00, places=2, msg=label)
            self.assertAlmostEqual(parsed["total_with_tax"], 10600.00, places=2, msg=label)
            self.assertTrue(parsed["deductible_tax"], label)
            self.assertEqual(parsed["invoice_type"], "input", label)

            fc = parsed["field_confidences"]
            for req_key in ("invoice_no", "invoice_date", "seller_name", "total_amount", "total_with_tax"):
                self.assertIn(req_key, fc, f"{label} 缺少字段置信度: {req_key}")
                self.assertGreaterEqual(fc[req_key], 0.80, f"{label} 字段 {req_key} 置信度偏低: {fc[req_key]}")

            self.assertGreaterEqual(len(parsed["preview_entries"]), 2, label)
            self.assertAlmostEqual(
                sum(e["debit"] for e in parsed["preview_entries"]),
                sum(e["credit"] for e in parsed["preview_entries"]),
                places=2,
            )

        # 一键导入并生成平衡已过账凭证 + 验证 InvoiceVoucher 关联
        batch_res = batch_import_and_generate_vouchers(self.lid, [parsed_png], auto_post=True)
        self.assertEqual(batch_res["created_invoices"], 1)
        self.assertEqual(batch_res["created_vouchers"], 1)
        self.assertEqual(len(batch_res["errors"]), 0)
        created_info = batch_res["results"][0]
        self.assertEqual(created_info["voucher_status"], "posted")
        linked = InvoiceService.get_vouchers(self.lid, created_info["invoice_id"])
        self.assertEqual(len(linked), 1)
        self.assertEqual(linked[0]["voucher_no"], created_info["voucher_no"])

    def test_03_rotated_90_degree_invoice_auto_rectification(self):
        """实测旋转 90° 歪斜中文发票图经方向自动纠偏后仍精准还原全部核心字段。"""
        base_img = _render_vat_invoice_pil(
            invoice_no="26312000000991122334",
            net_amount="5000.00",
            tax_amount="300.00",
            gross_amount="5300.00",
        )
        rotated_img = base_img.transpose(Image.Transpose.ROTATE_90)
        rot_jpg = _pil_to_bytes(rotated_img, "JPEG")
        base_img.close()
        rotated_img.close()

        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=False):
            parsed = parse_einvoice_bytes("skewed_90.jpg", rot_jpg, ledger_id=self.lid)

        self.assertEqual(parsed["parse_source"], "paddleocr_offline")
        self.assertIn(parsed["rotated_angle"], (90, 270))
        self.assertGreaterEqual(parsed["ocr_confidence"], 0.85)
        self.assertEqual(parsed["invoice_no"], "26312000000991122334")
        self.assertAlmostEqual(parsed["total_amount"], 5000.00, places=2)
        self.assertAlmostEqual(parsed["tax_amount"], 300.00, places=2)
        self.assertAlmostEqual(parsed["total_with_tax"], 5300.00, places=2)
        self.assertIn("上海星河云计算", parsed["seller_name"])

    def test_04_scanned_image_only_pdf_auto_ocr(self):
        """实测无文字层纯图片扫描版 PDF 自动光栅化送入离线 PaddleOCR 并精准还原字段。"""
        inv_img = _render_vat_invoice_pil(
            invoice_no="26312000000775533119",
            net_amount="8000.00",
            tax_amount="480.00",
            gross_amount="8480.00",
        )
        scanned_pdf = _render_scanned_image_only_pdf(inv_img)
        inv_img.close()

        # 先硬核确认该 PDF 确实无任何可提取文字层
        raw_pdf_text = "".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(scanned_pdf)).pages).strip()
        self.assertEqual(raw_pdf_text, "", "测试用扫描 PDF 必须不含文字层")

        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=False):
            parsed = parse_einvoice_bytes("scanned_vat.pdf", scanned_pdf, ledger_id=self.lid)

        self.assertEqual(parsed["format"], "pdf")
        self.assertEqual(parsed["parse_source"], "paddleocr_pdf_scan")
        self.assertIn("PaddleOCR", parsed["ocr_engine"])
        self.assertGreaterEqual(parsed["ocr_confidence"], 0.85)
        self.assertFalse(parsed["needs_manual_fill"])
        self.assertEqual(parsed["invoice_no"], "26312000000775533119")
        self.assertEqual(parsed["invoice_date"], "2026-05-12")
        self.assertAlmostEqual(parsed["total_amount"], 8000.00, places=2)
        self.assertAlmostEqual(parsed["tax_amount"], 480.00, places=2)
        self.assertAlmostEqual(parsed["total_with_tax"], 8480.00, places=2)
        self.assertIn("上海星河云计算", parsed["seller_name"])

    def test_05_bank_transfer_slip_ocr_and_voucher_creation(self):
        """实测银行电子转账回单离线 OCR 识别、借贷凭证建议与一键生成草稿凭证。"""
        slip_img = _render_bank_slip_pil()
        slip_png = _pil_to_bytes(slip_img, "PNG")
        slip_img.close()

        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=False):
            receipt = parse_receipt_bytes("icbc_slip.png", slip_png, ledger_id=self.lid)

        self.assertEqual(receipt["receipt_type"], "bank_slip")
        self.assertGreaterEqual(receipt["ocr_confidence"], 0.85)
        self.assertEqual(receipt["transaction_date"], "2026-05-15")
        self.assertAlmostEqual(receipt["amount"], 4500.00, places=2)
        self.assertIn("中国工商银行", receipt["bank_name"])
        self.assertIn("北京云算软件", receipt["counterparty_name"])
        self.assertIn("财务软件", receipt["summary"])
        self.assertFalse(receipt["needs_manual_fill"])
        self.assertEqual(len(receipt["preview_entries"]), 2)
        self.assertAlmostEqual(
            sum(e["debit"] for e in receipt["preview_entries"]),
            sum(e["credit"] for e in receipt["preview_entries"]),
            places=2,
        )

        created = create_voucher_from_receipt(self.lid, receipt, auto_post=False)
        self.assertTrue(created["voucher_no"].startswith("PZ"))
        self.assertEqual(created["voucher_status"], "draft")
        self.assertAlmostEqual(created["amount"], 4500.00, places=2)

    def test_06_ten_consecutive_inferences_and_disabled_fallback(self):
        """验证连续 10 次离线推理稳定性及禁用 OCR 时零伪造金额降级。"""
        inv_img = _render_vat_invoice_pil()
        png_bytes = _pil_to_bytes(inv_img, "PNG")
        inv_img.close()

        elapsed_list: list[float] = []
        for _ in range(10):
            res = run_ocr_on_image_bytes(png_bytes, auto_rotate=True)
            self.assertTrue(res["available"])
            self.assertGreaterEqual(res["avg_confidence"], 0.85)
            elapsed_list.append(res["elapsed_ms"])
        self.assertEqual(len(elapsed_list), 10)

        with patch.dict(os.environ, {"OPENAI_API_KEY": "", "NIVO_OCR_BACKEND": "disabled"}, clear=False):
            fallback = parse_einvoice_bytes("offline_disabled.png", png_bytes, ledger_id=self.lid)
        self.assertEqual(fallback["parse_source"], "image_template")
        self.assertTrue(fallback["needs_manual_fill"])
        self.assertEqual(fallback["total_amount"], 0.0)
        self.assertEqual(fallback["total_with_tax"], 0.0)


if __name__ == "__main__":
    unittest.main()
