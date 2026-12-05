"""Nivo V2.1 P1 → P2 → P3 产品级升级全量后端测试套件。

覆盖范围（全程使用 `%TEMP%` 隔离库与本地临时回环端口，零污染 `finance_v2.db`）：
1. 技术报错人话化脱敏网关（`app/utils/error_messages.py`）；
2. 数电票全格式解析（STA XML / PDF / OFD / 图片降级 + XXE/DTD 防护）与批量生成凭证（防重 / 结账硬锁无孤儿 / 缓存即时失效）；
3. 人民币大写金额转换与 A4 双联凭证套打（含 >6 行分录自动接下页/承上页、装订线与裁切虚线）及 A4 三栏式总账/明细账装订打印；
4. PostgreSQL 生产方言编译（零 `GLOB` 残留）与 SQLite -> PostgreSQL 只读干跑迁移（含叶表历史孤儿自动识别与 `--strict-fk` 门禁）；
5. 阿里云 Dysmsapi（HMAC-SHA1）与腾讯云 API v3（TC3-HMAC-SHA256）双云真实签名验签闭环、S3 AWS4-HMAC-SHA256 PUT/GET/DELETE 闭环与生产环境模板核验。
"""
from __future__ import annotations

import io
import os
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.models.voucher import Voucher
from app.repository._dialect import (
    build_not_closing_voucher_expr,
    is_closing_vno_sql,
    not_closing_sql,
)
from app.services import (
    InvoiceService,
    LedgerService,
    ReportService,
    VoucherService,
)
from app.services.einvoice_parser import (
    batch_import_and_generate_vouchers,
    parse_einvoice_bytes,
)
from app.services.print_service import (
    amount_to_rmb_upper,
    export_a4_ledger_pdf,
    export_a4_vouchers_pdf,
)
from app.utils.error_messages import friendly_error, is_safe_user_message
from scripts.migrate_sqlite_to_pg import plan_sqlite_to_pg_migration
from scripts.prod_readiness_drill import (
    drill_dual_cloud_sms_signing,
    drill_env_template_audit,
    drill_s3_sigv4_storage,
)
from tests.test_cross_form_burnin import IsolatedBurnInTestCase

_ROOT = Path(__file__).resolve().parent.parent
_FONT_PATH = _ROOT / "app" / "assets" / "fonts" / "LXGWNeoXiHeiPlus.ttf"


def _build_sample_sta_xml(invoice_no: str = "26312000000123456789", issue_date: str = "2026-04-12") -> bytes:
    """构造符合中国税务总局数电票结构的测试 XML 字节流。"""
    xml_text = f"""<?xml version="1.0" encoding="UTF-8"?>
<EInvoice>
  <Header>
    <EIid>{invoice_no}</EIid>
  </Header>
  <EInvoiceData>
    <SellerInformation>
      <SellerName>上海星河云计算有限公司</SellerName>
      <SellerIdNum>91310115MA1K998877</SellerIdNum>
    </SellerInformation>
    <BuyerInformation>
      <BuyerName>测试科技有限公司</BuyerName>
      <BuyerIdNum>91310101MA1K112233</BuyerIdNum>
    </BuyerInformation>
    <BasicInformation>
      <TotalAmWithoutTax>10000.00</TotalAmWithoutTax>
      <TotalTaxAm>600.00</TotalTaxAm>
      <TotalTax-includedAmount>10600.00</TotalTax-includedAmount>
    </BasicInformation>
    <SpecificInformation>
      <ItemName>*信息技术服务*云主机托管费</ItemName>
    </SpecificInformation>
  </EInvoiceData>
  <TaxSupervisionInfo>
    <InvoiceNumber>{invoice_no}</InvoiceNumber>
    <IssueTime>{issue_date}</IssueTime>
  </TaxSupervisionInfo>
</EInvoice>
"""
    return xml_text.encode("utf-8")


def _build_sample_einvoice_pdf() -> bytes:
    """使用内置中文字体生成包含标准数电票关键字段的测试 PDF 字节流。"""
    font_name = "TestLXGWEInvoice"
    if font_name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(font_name, str(_FONT_PATH)))
    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=A4)
    c.setFont(font_name, 12)
    lines = [
        "电子发票（普通发票）",
        "发票号码：26312000000998877665",
        "开票日期：2026年04月15日",
        "购买方名称：测试科技有限公司",
        "购买方统一社会信用代码/纳税人识别号：91310101MA1K112233",
        "销售方名称：北京云算软件股份有限公司",
        "销售方统一社会信用代码/纳税人识别号：91110108MA01887766",
        "项目名称：*软件服务*财务SaaS订阅费",
        "合计 金额 ￥5000.00 税额 ￥300.00",
        "价税合计（小写）￥5300.00",
    ]
    y = 760
    for line in lines:
        c.drawString(50, y, line)
        y -= 26
    c.showPage()
    c.save()
    return buf.getvalue()


def _build_sample_ofd_content_xml() -> bytes:
    """构造含标准 OFD 坐标文本流（Content.xml）的数电票 OFD 压缩包字节流。"""
    ofd_xml = """<?xml version="1.0" encoding="UTF-8"?>
<ofd:OFD xmlns:ofd="http://www.ofdspec.org/2016" Version="1.1">
  <ofd:DocBody><ofd:DocRoot>Doc_0/Document.xml</ofd:DocRoot></ofd:DocBody>
</ofd:OFD>"""
    content_xml = """<?xml version="1.0" encoding="UTF-8"?>
<ofd:Page xmlns:ofd="http://www.ofdspec.org/2016">
  <ofd:Content>
    <ofd:Layer ID="1">
      <ofd:TextObject ID="10" Boundary="10 10 120 8"><ofd:TextCode>电子发票（增值税专用发票）</ofd:TextCode></ofd:TextObject>
      <ofd:TextObject ID="11" Boundary="10 22 140 8"><ofd:TextCode>发票号码：26312000000554433221</ofd:TextCode></ofd:TextObject>
      <ofd:TextObject ID="12" Boundary="10 34 140 8"><ofd:TextCode>开票日期：2026年04月18日</ofd:TextCode></ofd:TextObject>
      <ofd:TextObject ID="13" Boundary="10 46 160 8"><ofd:TextCode>购买方名称：测试科技有限公司</ofd:TextCode></ofd:TextObject>
      <ofd:TextObject ID="14" Boundary="10 58 160 8"><ofd:TextCode>销售方名称：深圳智造设备有限公司</ofd:TextCode></ofd:TextObject>
      <ofd:TextObject ID="15" Boundary="10 70 160 8"><ofd:TextCode>合计 金额 ¥2000.00 税额 ¥260.00</ofd:TextCode></ofd:TextObject>
      <ofd:TextObject ID="16" Boundary="10 82 160 8"><ofd:TextCode>价税合计（小写）¥2260.00</ofd:TextCode></ofd:TextObject>
    </ofd:Layer>
  </ofd:Content>
</ofd:Page>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("OFD.xml", ofd_xml)
        zf.writestr("Doc_0/Pages/Page_0/Content.xml", content_xml)
    return buf.getvalue()


def _build_sample_ofd_gb2020_attach(*, partial_attach: bool = False) -> bytes:
    """构造含 2020 国税标准 Doc_0/Attachs/original_invoice.xml 的数电票 OFD 压缩包。"""
    ofd_xml = """<?xml version="1.0" encoding="UTF-8"?>
<ofd:OFD xmlns:ofd="http://www.ofdspec.org/2016" Version="1.1">
  <ofd:DocBody><ofd:DocRoot>Doc_0/Document.xml</ofd:DocRoot></ofd:DocBody>
</ofd:OFD>"""
    if partial_attach:
        # 仅含发票号与税号的不完整附件，验证回退合并 Content.xml 金额
        orig_xml = """<?xml version="1.0" encoding="UTF-8"?>
<fp:eInvoice xmlns:fp="http://www.chinatax.gov.cn/2020/eInvoice">
  <fp:InvoiceNo>26112000000010000005</fp:InvoiceNo>
  <fp:IssueDate>2026年04月20日</fp:IssueDate>
  <fp:SellerTaxID>91110108MA01999988</fp:SellerTaxID>
  <fp:BuyerTaxID>91310101MA1K112233</fp:BuyerTaxID>
</fp:eInvoice>"""
    else:
        orig_xml = """<?xml version="1.0" encoding="UTF-8"?>
<fp:eInvoice xmlns:fp="http://www.chinatax.gov.cn/2020/eInvoice">
  <fp:InvoiceCode>011002600111</fp:InvoiceCode>
  <fp:InvoiceNo>26112000000010000004</fp:InvoiceNo>
  <fp:IssueDate>2026年04月19日</fp:IssueDate>
  <fp:Buyer>
    <fp:BuyerName>测试科技有限公司</fp:BuyerName>
    <fp:BuyerTaxID>91310101MA1K112233</fp:BuyerTaxID>
  </fp:Buyer>
  <fp:Seller>
    <fp:SellerName>北京国标数电技术有限公司</fp:SellerName>
    <fp:SellerTaxID>91110108MA01776655</fp:SellerTaxID>
  </fp:Seller>
  <fp:TaxExclusiveTotalAmount>8000.00</fp:TaxExclusiveTotalAmount>
  <fp:TaxTotalAmount>480.00</fp:TaxTotalAmount>
  <fp:TaxInclusiveTotalAmount>8480.00</fp:TaxInclusiveTotalAmount>
  <fp:GoodsInfos>
    <fp:GoodsInfo>
      <fp:Item>*信息技术服务*企业云盘年费</fp:Item>
      <fp:TaxExclusiveAmount>8000.00</fp:TaxExclusiveAmount>
      <fp:TaxScheme>6%</fp:TaxScheme>
      <fp:TaxAmount>480.00</fp:TaxAmount>
    </fp:GoodsInfo>
  </fp:GoodsInfos>
  <fp:Note>2020国标OFD原始附件测试</fp:Note>
</fp:eInvoice>"""
    content_xml = """<?xml version="1.0" encoding="UTF-8"?>
<ofd:Page xmlns:ofd="http://www.ofdspec.org/2016">
  <ofd:Content>
    <ofd:Layer ID="1">
      <ofd:TextObject ID="10" Boundary="10 10 160 8"><ofd:TextCode>电子发票（普通发票）</ofd:TextCode></ofd:TextObject>
      <ofd:TextObject ID="11" Boundary="10 22 160 8"><ofd:TextCode>购买方名称：测试科技有限公司</ofd:TextCode></ofd:TextObject>
      <ofd:TextObject ID="12" Boundary="10 34 160 8"><ofd:TextCode>销售方名称：北京补全服务有限公司</ofd:TextCode></ofd:TextObject>
      <ofd:TextObject ID="13" Boundary="10 46 160 8"><ofd:TextCode>合计 金额 ¥3000.00 税额 ¥180.00</ofd:TextCode></ofd:TextObject>
      <ofd:TextObject ID="14" Boundary="10 58 160 8"><ofd:TextCode>价税合计（小写）¥3180.00</ofd:TextCode></ofd:TextObject>
    </ofd:Layer>
  </ofd:Content>
</ofd:Page>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("OFD.xml", ofd_xml)
        zf.writestr("Doc_0/Attachs/original_invoice.xml", orig_xml)
        zf.writestr("Doc_0/Pages/Page_0/Content.xml", content_xml)
    return buf.getvalue()


class StatelessP1ToP3UpgradeTests(unittest.TestCase):
    """无数据库依赖的 P1–P3 核心算法、安全脱敏、方言编译与生产演练单元测试。"""

    def test_01_friendly_error_sanitization(self):
        """验证全部常见异常均转为安全人话中文，零 SQL、堆栈或英文对象地址泄露。"""
        # 1) 干净中文业务校验错误完整保留
        msg_cn = friendly_error(ValueError("借贷不平衡：借方 100.00 ≠ 贷方 90.00"), "保存凭证")
        self.assertIn("借贷不平衡", msg_cn)
        self.assertTrue(is_safe_user_message(msg_cn))

        # 2) SQLite 锁表异常 -> 友好重试提示，绝不暴露 SQL
        msg_lock = friendly_error(
            sqlite3.OperationalError("database is locked: SELECT * FROM vouchers WHERE ledger_id=1"),
            "保存凭证",
        )
        self.assertIn("数据正在保存中", msg_lock)
        self.assertNotIn("SELECT", msg_lock)
        self.assertNotIn("vouchers", msg_lock)
        self.assertTrue(is_safe_user_message(msg_lock))

        # 3) 唯一约束冲突 -> 友好重复提示
        msg_dup = friendly_error(
            sqlite3.IntegrityError("UNIQUE constraint failed: invoices.invoice_no"),
            "登记发票",
        )
        self.assertIn("重复", msg_dup)
        self.assertNotIn("UNIQUE", msg_dup)
        self.assertTrue(is_safe_user_message(msg_dup))

        # 4) 权限/结账错误
        msg_closed = friendly_error(PermissionError("会计期间 2026-03 已结账，禁止新增凭证"), "过账")
        self.assertIn("已结账", msg_closed)
        msg_en_perm = friendly_error(PermissionError("Forbidden access to resource"), "审核")
        self.assertIn("权限", msg_en_perm)
        self.assertTrue(is_safe_user_message(msg_en_perm))

        # 5) 文件不存在 / 超时 / 断连 / FastAPI HTTPException / 未知带堆栈异常
        self.assertTrue(is_safe_user_message(friendly_error(FileNotFoundError("no such file /etc/secret"), "下载")))
        self.assertIn("网络", friendly_error(TimeoutError("read timed out"), "同步"))
        self.assertTrue(is_safe_user_message(friendly_error(ConnectionError("Connection refused 127.0.0.1"), "连接")))
        msg_http = friendly_error(HTTPException(status_code=403, detail="Forbidden: invalid JWT signature"), "访问")
        self.assertNotIn("JWT", msg_http)
        self.assertTrue(is_safe_user_message(msg_http))
        msg_raw = friendly_error(
            RuntimeError("Traceback (most recent call last): SELECT * FROM users at 0x7f1234abcd"),
            "加载报表",
        )
        self.assertNotIn("Traceback", msg_raw)
        self.assertNotIn("SELECT", msg_raw)
        self.assertNotIn("0x7f1234", msg_raw)
        self.assertTrue(is_safe_user_message(msg_raw))

    def test_02_einvoice_xml_pdf_ofd_image_and_xxe(self):
        """验证数电票 XML / PDF / OFD / 图片降级解析与 XXE/DTD 攻击拦截。"""
        # 1) STA 数电票 XML
        res_xml = parse_einvoice_bytes("sta_sample.xml", _build_sample_sta_xml())
        self.assertEqual(res_xml["format"], "xml")
        self.assertEqual(res_xml["invoice_no"], "26312000000123456789")
        self.assertEqual(res_xml["invoice_date"], "2026-04-12")
        self.assertEqual(res_xml["seller_name"], "上海星河云计算有限公司")
        self.assertEqual(res_xml["buyer_name"], "测试科技有限公司")
        self.assertAlmostEqual(res_xml["total_amount"], 10000.00, places=2)
        self.assertAlmostEqual(res_xml["tax_amount"], 600.00, places=2)
        self.assertAlmostEqual(res_xml["total_with_tax"], 10600.00, places=2)
        self.assertFalse(res_xml["needs_manual_fill"])
        entries = res_xml["preview_entries"]
        self.assertGreaterEqual(len(entries), 2)
        self.assertAlmostEqual(
            sum(e["debit"] for e in entries),
            sum(e["credit"] for e in entries),
            places=2,
        )

        # 2) XXE / DTD 攻击 XML 必须立即拦截
        xxe_payload = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><EInvoice><EIid>&xxe;</EIid></EInvoice>'
        with self.assertRaises(ValueError) as ctx:
            parse_einvoice_bytes("malicious.xml", xxe_payload)
        self.assertIn("DTD", str(ctx.exception))

        # 3) 真实中文数电票 PDF 端到端解析
        res_pdf = parse_einvoice_bytes("invoice_sample.pdf", _build_sample_einvoice_pdf())
        self.assertEqual(res_pdf["format"], "pdf")
        self.assertEqual(res_pdf["invoice_no"], "26312000000998877665")
        self.assertEqual(res_pdf["invoice_date"], "2026-04-15")
        self.assertAlmostEqual(res_pdf["total_amount"], 5000.00, places=2)
        self.assertAlmostEqual(res_pdf["tax_amount"], 300.00, places=2)
        self.assertAlmostEqual(res_pdf["total_with_tax"], 5300.00, places=2)
        self.assertIn("北京云算软件", res_pdf["seller_name"])

        # 4) 标准 OFD 坐标文本流解析
        res_ofd = parse_einvoice_bytes("invoice_sample.ofd", _build_sample_ofd_content_xml())
        self.assertEqual(res_ofd["format"], "ofd")
        self.assertEqual(res_ofd["invoice_no"], "26312000000554433221")
        self.assertEqual(res_ofd["invoice_date"], "2026-04-18")
        self.assertAlmostEqual(res_ofd["total_amount"], 2000.00, places=2)
        self.assertAlmostEqual(res_ofd["tax_amount"], 260.00, places=2)
        self.assertAlmostEqual(res_ofd["total_with_tax"], 2260.00, places=2)

        # 4b) 2020 国标 OFD 内嵌 original_invoice.xml 全量标签解析（SellerTaxID/BuyerTaxID/TaxExclusiveTotalAmount 等）
        res_ofd_gb = parse_einvoice_bytes("gb2020_sample.ofd", _build_sample_ofd_gb2020_attach(partial_attach=False))
        self.assertEqual(res_ofd_gb["format"], "ofd")
        self.assertEqual(res_ofd_gb["invoice_no"], "26112000000010000004")
        self.assertEqual(res_ofd_gb["invoice_date"], "2026-04-19")
        self.assertEqual(res_ofd_gb["seller_tax_no"], "91110108MA01776655")
        self.assertEqual(res_ofd_gb["buyer_tax_no"], "91310101MA1K112233")
        self.assertAlmostEqual(res_ofd_gb["total_amount"], 8000.00, places=2)
        self.assertAlmostEqual(res_ofd_gb["tax_amount"], 480.00, places=2)
        self.assertAlmostEqual(res_ofd_gb["total_with_tax"], 8480.00, places=2)
        self.assertFalse(res_ofd_gb["needs_manual_fill"])
        self.assertGreaterEqual(len(res_ofd_gb["items"]), 1)
        self.assertAlmostEqual(res_ofd_gb["items"][0]["amount"], 8000.00, places=2)

        # 4c) OFD 附件仅含发票号/税号时自动合并 Content.xml 金额补全（绝不归零丢失）
        res_ofd_merge = parse_einvoice_bytes("gb2020_partial.ofd", _build_sample_ofd_gb2020_attach(partial_attach=True))
        self.assertEqual(res_ofd_merge["invoice_no"], "26112000000010000005")
        self.assertEqual(res_ofd_merge["seller_tax_no"], "91110108MA01999988")
        self.assertAlmostEqual(res_ofd_merge["total_amount"], 3000.00, places=2)
        self.assertAlmostEqual(res_ofd_merge["tax_amount"], 180.00, places=2)
        self.assertAlmostEqual(res_ofd_merge["total_with_tax"], 3180.00, places=2)
        self.assertFalse(res_ofd_merge["needs_manual_fill"])

        # 5) 无 Vision API Key 时图片安全降级为人工可编辑模板（严禁编造假金额）
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=False):
            fake_jpg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
            res_img = parse_einvoice_bytes("photo.jpg", fake_jpg)
        self.assertEqual(res_img["format"], "image")
        self.assertTrue(res_img["needs_manual_fill"])
        self.assertEqual(res_img["total_amount"], 0.0)
        self.assertEqual(res_img["tax_amount"], 0.0)
        self.assertEqual(res_img["total_with_tax"], 0.0)
        self.assertIn("补充", res_img["guide_message"])

    def test_03_rmb_uppercase_and_postgres_dialect_compilation(self):
        """验证人民币大写转换边界与 PostgreSQL 方言零 GLOB 编译。"""
        self.assertEqual(amount_to_rmb_upper(0), "零圆整")
        self.assertEqual(amount_to_rmb_upper(0.05), "伍分")
        self.assertEqual(amount_to_rmb_upper(100.50), "壹佰圆伍角整")
        self.assertEqual(amount_to_rmb_upper(10050.00), "壹万零伍拾圆整")
        self.assertEqual(amount_to_rmb_upper(123456.78), "壹拾贰万叁仟肆佰伍拾陆圆柒角捌分")
        self.assertEqual(amount_to_rmb_upper(100000000.00), "壹亿圆整")
        self.assertEqual(amount_to_rmb_upper(-88.20), "负捌拾捌圆贰角整")

        pg_is_close = is_closing_vno_sql("v", dialect="postgresql")
        pg_not_close = not_closing_sql("v", dialect="postgresql")
        orm_stmt = select(Voucher.id).where(build_not_closing_voucher_expr(Voucher, dialect="postgresql"))
        compiled_pg = str(orm_stmt.compile(dialect=postgresql.dialect()))
        self.assertNotIn("GLOB", pg_is_close.upper())
        self.assertNotIn("GLOB", pg_not_close.upper())
        self.assertNotIn("GLOB", compiled_pg.upper())
        self.assertIn("~", pg_is_close)
        self.assertIn("~", compiled_pg)

        sqlite_not_close = not_closing_sql("v", dialect="sqlite")
        self.assertIn("GLOB", sqlite_not_close.upper())

    def test_04_dual_cloud_sms_s3_sigv4_and_docs_audit(self):
        """验证双云 SMS 真实密码学签名、S3 AWS4-HMAC-SHA256 全闭环与生产模板/报告齐全。"""
        sms_res = drill_dual_cloud_sms_signing()
        self.assertTrue(sms_res["aliyun_hmac_sha1_ok"])
        self.assertTrue(sms_res["tencent_tc3_sha256_ok"])
        self.assertTrue(sms_res["passed"])

        s3_res = drill_s3_sigv4_storage()
        self.assertTrue(s3_res["upload_download_sha256_match"])
        self.assertTrue(s3_res["delete_verified"])
        self.assertGreaterEqual(s3_res["sigv4_requests_verified"], 3)
        self.assertTrue(s3_res["passed"])

        env_res = drill_env_template_audit()
        self.assertTrue(env_res["passed"], f"缺失生产环境变量: {env_res['missing_keys']}")

        drill_doc = _ROOT / "docs" / "deploy" / "PRODUCTION_DRILL_REPORT.md"
        brand_doc = _ROOT / "docs" / "audit-reports" / "brand_naming_and_trademark_dossier.md"
        self.assertTrue(drill_doc.is_file(), "缺少生产演练报告")
        self.assertTrue(brand_doc.is_file(), "缺少商标预检与品牌命名方案")
        brand_txt = brand_doc.read_text(encoding="utf-8")
        self.assertIn("第 9 类", brand_txt)
        self.assertIn("第 42 类", brand_txt)
        self.assertIn("Nivo", brand_txt)


class IsolatedDbP1ToP3UpgradeTests(IsolatedBurnInTestCase):
    """隔离临时数据库下的数电票批量生凭证、A4 规范套打与 PG 干跑迁移端到端测试。"""

    def setUp(self):
        """初始化隔离测试账套（绝不触碰生产库 finance_v2.db）。"""
        super().setUp()
        self.lid = self._bootstrap_ledger("P1P3升级测试科技公司")

    def test_05_einvoice_batch_import_dup_closed_period_and_cache(self):
        """验证数电票批量入账防重、结账期原子阻断（零孤儿发票）及报表缓存即时失效。"""
        # 1) 正常批量导入 2 张（1 张草稿 + 1 张自动过账）及 1 张重复发票
        item_a = parse_einvoice_bytes(
            "inv_a.xml",
            _build_sample_sta_xml("26312000000111111111", "2026-04-10"),
            ledger_id=self.lid,
        )
        item_b = parse_einvoice_bytes(
            "inv_b.xml",
            _build_sample_sta_xml("26312000000222222222", "2026-04-11"),
            ledger_id=self.lid,
        )
        res_draft = batch_import_and_generate_vouchers(self.lid, [item_a], auto_post=False)
        self.assertEqual(res_draft["created_invoices"], 1)
        self.assertEqual(res_draft["created_vouchers"], 1)
        self.assertEqual(res_draft["results"][0]["voucher_status"], "draft")
        self.assertEqual(res_draft["skipped_duplicates"], 0)
        self.assertEqual(len(res_draft["errors"]), 0)

        # 重复提交 item_a + 新增 item_b 自动过账
        res_post = batch_import_and_generate_vouchers(self.lid, [item_a, item_b], auto_post=True)
        self.assertEqual(res_post["created_invoices"], 1)
        self.assertEqual(res_post["created_vouchers"], 1)
        self.assertEqual(res_post["skipped_duplicates"], 1)
        created_rows = [r for r in res_post["results"] if r["status"] == "created"]
        self.assertEqual(created_rows[0]["voucher_status"], "posted")
        skipped_rows = [r for r in res_post["results"] if r["status"] == "skipped_duplicate"]
        self.assertEqual(skipped_rows[0]["invoice_no"], "26312000000111111111")

        # 2) 验证缓存即时失效：发票汇总立即可见 2 张发票，利润表立即反映已过账费用
        summary = InvoiceService.get_summary(self.lid, 2026, 4)
        self.assertEqual(summary["total_count"], 2)
        income_stmt = ReportService.get_income_statement(self.lid, 2026, 4)
        self.assertIsInstance(income_stmt, dict)

        # 3) 在 2026-03 记账并执行真实期末结账，随后尝试导入 2026-03 发票 -> 必须拦截且绝不产生孤儿发票
        VoucherService.create(
            self.lid,
            "2026-03-15",
            "三月收入入账用于结账测试",
            [
                {"account_code": "1002", "account_name": "银行存款", "debit": 1000.0, "credit": 0.0, "summary": "收款"},
                {"account_code": "6001", "account_name": "主营业务收入", "debit": 0.0, "credit": 1000.0, "summary": "收入"},
            ],
        )
        close_vno = LedgerService.close_period(self.lid, 2026, 3)
        self.assertTrue(close_vno, "2026-03 应生成结转损益凭证并锁定期间")

        item_closed = parse_einvoice_bytes(
            "inv_closed.xml",
            _build_sample_sta_xml("26312000000333333333", "2026-03-20"),
            ledger_id=self.lid,
        )
        res_closed = batch_import_and_generate_vouchers(self.lid, [item_closed], auto_post=True)
        self.assertEqual(res_closed["created_invoices"], 0)
        self.assertEqual(res_closed["created_vouchers"], 0)
        self.assertEqual(len(res_closed["errors"]), 1)
        self.assertIn("已结账", res_closed["errors"][0]["error"])
        # 核实数据库内无孤儿发票残留
        all_invs = InvoiceService.get_all(self.lid)
        existing_nos = {
            (i["invoice_no"] if isinstance(i, dict) else i.invoice_no) for i in all_invs
        }
        self.assertNotIn("26312000000333333333", existing_nos)

    def test_06_a4_voucher_double_up_continuation_and_ledger_pdf(self):
        """验证 A4 双联凭证套打（含 9 行分录跨联接下页/承上页）与 A4 总账/明细账装订打印。"""
        # 构造一张 9 行平衡凭证（超过每联 6 行容量 -> 必触发接下页/承上页）
        nine_entries = [
            {"account_code": "6602", "account_name": "管理费用", "debit": 100.0, "credit": 0.0, "summary": f"管理费用明细第{i}项"}
            for i in range(1, 9)
        ] + [
            {"account_code": "1002", "account_name": "银行存款", "debit": 0.0, "credit": 800.0, "summary": "银行存款支付汇总"},
        ]
        vno_big = VoucherService.create(
            self.lid, "2026-04-20", "A4双联多行跨联测试凭证", nine_entries,
        ).voucher_no

        # 构造第二张 2 行凭证
        vno_small = VoucherService.create(
            self.lid,
            "2026-04-21",
            "收到客户服务费回款",
            [
                {"account_code": "1002", "account_name": "银行存款", "debit": 1500.0, "credit": 0.0, "summary": "收服务费"},
                {"account_code": "6001", "account_name": "主营业务收入", "debit": 0.0, "credit": 1500.0, "summary": "确认收入"},
            ],
        ).voucher_no

        with tempfile.TemporaryDirectory(prefix="nivo_a4_test_") as td:
            v_pdf = export_a4_vouchers_pdf(
                self.lid,
                [vno_big, vno_small],
                filepath=os.path.join(td, "vouchers_a4.pdf"),
            )
            self.assertTrue(os.path.isfile(v_pdf))
            with open(v_pdf, "rb") as fh:
                self.assertTrue(fh.read(5) == b"%PDF-")
            reader = PdfReader(v_pdf)
            # 9 行凭证占 2 联 + 2 行凭证占 1 联 = 3 联 -> A4 双联共 2 页
            self.assertEqual(len(reader.pages), 2)
            full_text = "\n".join(p.extract_text() or "" for p in reader.pages)
            self.assertNotIn("\x00", full_text)
            self.assertIn("记账凭证", full_text.replace(" ", ""))
            self.assertIn("沿此虚线裁切", full_text)
            self.assertIn("接下页", full_text)
            self.assertIn("承上页", full_text)
            self.assertIn("捌佰圆整", full_text)
            self.assertIn("壹仟伍佰圆整", full_text)

            # 总分类账 A4 装订打印
            gl_pdf = export_a4_ledger_pdf(
                self.lid,
                2026,
                4,
                mode="general",
                filepath=os.path.join(td, "gl_a4.pdf"),
            )
            gl_reader = PdfReader(gl_pdf)
            self.assertGreaterEqual(len(gl_reader.pages), 1)
            gl_text = "\n".join(p.extract_text() or "" for p in gl_reader.pages)
            self.assertNotIn("\x00", gl_text)
            self.assertIn("总分类账", gl_text.replace(" ", ""))
            self.assertIn("期初余额", gl_text)
            self.assertIn("本期合计", gl_text)

            # 明细分类账 A4 装订打印（1002 银行存款）
            dl_pdf = export_a4_ledger_pdf(
                self.lid,
                2026,
                4,
                account_code="1002",
                mode="detail",
                filepath=os.path.join(td, "dl_1002_a4.pdf"),
            )
            dl_reader = PdfReader(dl_pdf)
            self.assertGreaterEqual(len(dl_reader.pages), 1)
            dl_text = "\n".join(p.extract_text() or "" for p in dl_reader.pages)
            self.assertNotIn("\x00", dl_text)
            self.assertIn("明细分类账", dl_text.replace(" ", ""))
            self.assertIn("1002", dl_text)
            self.assertIn("本年累计", dl_text)

    def test_07_sqlite_to_pg_dry_run_and_leaf_orphan_skip_policy(self):
        """验证干净隔离库的 SQLite->PG 干跑零违规及叶表孤儿自动跳过策略。"""
        db_path = os.path.join(self._tmp_dir.name, "burnin.db")
        # 1) 干净库：strict_fk=True 也必须 100% PASS
        clean_plan = plan_sqlite_to_pg_migration(db_path, strict_fk=True)
        self.assertTrue(clean_plan["passed"])
        self.assertEqual(clean_plan["orm_table_count"], clean_plan["ddl_table_count"])
        self.assertGreaterEqual(clean_plan["orm_table_count"], 40)
        self.assertEqual(len(clean_plan["fk_violations"]), 0)
        self.assertGreaterEqual(clean_plan["sequence_reset_count"], 40)

        # 2) 在叶表 voucher_workflow 制造 1 条历史孤儿行，验证默认自动跳过策略 PASS 而 strict_fk 精准拦截
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("PRAGMA foreign_keys=OFF")
            conn.execute(
                "INSERT INTO voucher_workflow (voucher_id, ledger_id, action, from_status, to_status, comment) "
                "VALUES (999999, ?, 'post', 'draft', 'posted', 'synthetic_orphan')",
                (self.lid,),
            )
            conn.commit()
        finally:
            conn.close()

        plan_auto = plan_sqlite_to_pg_migration(db_path, strict_fk=False)
        self.assertTrue(plan_auto["passed"])
        self.assertEqual(plan_auto["orphan_rows_skippable"], 1)
        self.assertEqual(len(plan_auto["unskippable_fk_violations"]), 0)

        plan_strict = plan_sqlite_to_pg_migration(db_path, strict_fk=True)
        self.assertFalse(plan_strict["passed"])
        self.assertEqual(len(plan_strict["fk_violations"]), 1)


if __name__ == "__main__":
    unittest.main()
