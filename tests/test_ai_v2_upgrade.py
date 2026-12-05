"""Nivo V2.1 AI 板块全面升级（Phase 1 + Phase 2 + Phase 3）全链路集成测试套件。

全程使用 `%TEMP%` 隔离 SQLite 数据库与隔离知识库目录（绝对零触碰 `finance_v2.db`），
严格通过 `-W error::ResourceWarning` 门禁，覆盖全部升级能力：
1. 100% 离线 12 工具 AI Copilot 意图路由、问答卡片与一键保存平衡草稿凭证；
2. 轻量红章 HSV 检测与文字核验（合规印章 `verified` vs 假章/错销方 `mismatch`）；
3. `ai_repository.py` 动态 DB_PATH 修复、只读拦截、复杂规则活跃计数与账套级 Few-Shot 历史凭证学习推荐；
4. 扫描版多行银行流水 PDF 表格 2D 行列坐标抽取与一键导入银行对账单；
5. `doc_to_markdown` 页码锚点与 Hybrid BM25 长 PDF 切片（`>3500` 字）带 `[来源: 文档名 · 第N页]` 溯源检索；
6. 现代 Anthropic `/v1/messages`（含 `tool_use`）与 Phase 3 置信度门控 VLM 融合（`>=0.85` 跳过 vs `<0.85` 触发）；
7. 12 项深度财务风险体检全规则触发核验；
8. 真实子进程 MCP Server JSON-RPC 2.0 over stdio 往返（账套隔离 + 默认只读拦截 + 开启草稿写 + 已结账期间硬锁拦截）。
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas

from app.repository.ai_repository import (
    AiRepository,
    _get_db_path,
    get_few_shot_examples,
    learn_from_posted_vouchers,
    recommend_accounts_for_document,
)
from app.services import (
    AccountService,
    ArApService,
    CounterpartyService,
    LedgerService,
    VoucherService,
    analysis_service,
    knowledge_service,
    llm_service,
)
from app.services._utils import run_async
from app.services.ai_copilot_service import copilot_service
from app.services.einvoice_parser import parse_einvoice_bytes
from app.services.ocr_engine import (
    detect_and_read_seal,
    doc_to_markdown,
    extract_bank_statement_table,
)
from tests.test_cross_form_burnin import IsolatedBurnInTestCase
from tests.test_paddleocr_upgrade import _pil_to_bytes, _render_vat_invoice_pil

_ROOT = Path(__file__).resolve().parent.parent
_FONT_PATH = _ROOT / "app" / "assets" / "fonts" / "LXGWNeoXiHeiPlus.ttf"


def _load_font(size: int) -> ImageFont.FreeTypeFont:
    """加载内置开源中文字体 LXGWNeoXiHeiPlus.ttf 用于动态合成票据与印章测试图。"""
    return ImageFont.truetype(str(_FONT_PATH), size=size)


def _stamp_red_seal_on_invoice(
    pil_img: Image.Image,
    *,
    company_text: str = "上海星河云计算有限公司",
    tax_no: str = "91310115MA1K998877",
    seal_label: str = "发票专用章",
) -> Image.Image:
    """在发票右下角空白区域动态盖印逼真的朱红色椭圆发票专用章（供红章检测与核验测试）。"""
    out = pil_img.copy()
    draw = ImageDraw.Draw(out)
    # 盖在右下角备注/销方区，避开金额数字
    x1, y1, x2, y2 = 1040, 725, 1390, 855
    red = (210, 24, 30)
    draw.ellipse([(x1, y1), (x2, y2)], outline=red, width=5)
    draw.ellipse([(x1 + 8, y1 + 8), (x2 - 8, y2 - 8)], outline=red, width=2)
    f_top = _load_font(22)
    f_mid = _load_font(19)
    f_bot = _load_font(22)
    draw.text((x1 + 36, y1 + 18), company_text[:12], fill=red, font=f_top)
    draw.text((x1 + 52, y1 + 54), tax_no, fill=red, font=f_mid)
    draw.text((x1 + 110, y1 + 86), seal_label, fill=red, font=f_bot)
    return out


def _render_scanned_bank_statement_pdf() -> bytes:
    """动态生成 0 文字层纯图像多行银行对账单流水扫描 PDF（测试 2D 表格行列抽取）。"""
    w, h = 1520, 960
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    f_title = _load_font(36)
    f_hdr = _load_font(24)
    f_row = _load_font(23)
    ink = (20, 26, 38)
    hdr_bg = (236, 242, 250)

    draw.text((480, 34), "招商银行企业账户交易明细对账单", fill=ink, font=f_title)
    draw.text((60, 92), "账户户名：烧机科技有限公司    账号：755901234510801", fill=ink, font=f_row)

    # 表头与列 X 位置
    cols_x = [60, 260, 560, 940, 1130, 1320]
    headers = ["交易日期", "摘要", "对方户名", "收入", "支出", "余额"]
    draw.rectangle([(48, 148), (1472, 202)], fill=hdr_bg, outline=(120, 135, 155), width=2)
    for cx, htxt in zip(cols_x, headers):
        draw.text((cx, 162), htxt, fill=ink, font=f_hdr)

    sample_rows = [
        ("2026-05-02", "收到项目服务费", "上海星辰科技有限公司", "18000.00", "0.00", "118000.00"),
        ("2026-05-06", "支付办公室房租", "上海物业管理有限公司", "0.00", "6500.00", "111500.00"),
        ("2026-05-10", "收到年度续费款", "北京智航软件有限公司", "12000.00", "0.00", "123500.00"),
        ("2026-05-15", "支付云服务器费", "上海星河云计算有限公司", "0.00", "3200.00", "120300.00"),
    ]
    y = 224
    for r in sample_rows:
        for cx, cell in zip(cols_x, r):
            draw.text((cx, y), cell, fill=ink, font=f_row)
        draw.line([(48, y + 48), (1472, y + 48)], fill=(215, 220, 230), width=1)
        y += 72

    pdf_buf = io.BytesIO()
    pw, ph = A4
    c = rl_canvas.Canvas(pdf_buf, pagesize=A4)
    im_buf = io.BytesIO(_pil_to_bytes(img, "PNG"))
    draw_w = pw - 40
    draw_h = draw_w * (img.height / img.width)
    c.drawImage(ImageReader(im_buf), 20, ph - 30 - draw_h, width=draw_w, height=draw_h)
    c.showPage()
    c.save()
    img.close()
    return pdf_buf.getvalue()


def _render_three_page_policy_pdf() -> bytes:
    """使用内置中文字体生成 >3600 字的 3 页企业财务制度 PDF（验证长文档切片与精确页码引用）。"""
    font_name = "TestPolicyLXGW"
    if font_name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(font_name, str(_FONT_PATH)))

    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=A4)
    pages_content = [
        [
            "第一章 财务报销总则与审批纪律",
            "第一条 本公司全体员工办理日常经营费用报销、采购付款与合同结算，均应遵循真实性、合法性、相关性原则。",
            "第二条 所有报销单据必须附合法合规的增值税数电票、财政票据或银行电子回单，严禁白条入账与拆单规避审批。",
        ] + [f"总则补充条款第{i}款：各部门负责人须在每月末前完成当月费用归集与凭证初审，保证财务核算口径统一与预算可控。" for i in range(1, 24)],
        [
            "第二章 差旅费与住宿报销细则",
            "第五条 差旅住宿补贴上限：一线城市每人每晚不超过 650 元，新一线及省会城市每人每晚不超过 480 元，需附增值税电子发票。",
            "第六条 城际交通优先选择高铁二等座或经济舱机票，市内交通凭电子行程单与发票实报实销，伙食补助按每人每天 120 元定额发放。",
        ] + [f"差旅细则补充说明第{i}款：出差人员须在返程后十个工作日内提交报销申请并上传全部电子发票原件以便进项税额及时抵扣。" for i in range(1, 24)],
        [
            "第三章 云算力与大额采购审批",
            "第九条 研发项目云算力采购单笔超过 50,000 元须经财务总监与 CTO 双签审批，并同步归档技术验收单与服务合同扫描件。",
            "第十条 合同付款节点须严格对照合同约定的里程碑执行，财务部核验发票专用章与销方税号一致后方可发起网银付款。",
        ] + [f"采购内控补充规定第{i}款：大额采购合同应执行三家比价并由法务与财务共同复核税率条款、开票时限及违约责任。" for i in range(1, 24)],
    ]

    for page_lines in pages_content:
        c.setFont(font_name, 10.5)
        y = 805
        for ln in page_lines:
            # 简单按 42 字换行防出界
            for start in range(0, len(ln), 42):
                c.drawString(42, y, ln[start : start + 42])
                y -= 17
                if y < 48:
                    break
        c.showPage()
    c.save()
    return buf.getvalue()


class AiV2UpgradeTests(IsolatedBurnInTestCase):
    """Nivo V2.1 AI 板块 Phase 1–3 全链路集成测试（严格隔离 `%TEMP%` DB 与知识库）。"""

    def setUp(self):
        """初始化隔离账套、独立知识库目录并构造基础账务数据。"""
        super().setUp()
        self._kb_tmp = tempfile.TemporaryDirectory(prefix="nivo_kb_test_")
        self._kb_env = patch.dict(os.environ, {"NIVO_KB_DIR": self._kb_tmp.name}, clear=False)
        self._kb_env.start()
        self.lid = self._bootstrap_ledger("AI升级测试科技公司")
        self.db_path = os.path.join(self._tmp_dir.name, "burnin.db")

        # 写入基础已过账收支凭证，确保全部 12 项报表与风险工具均有真实数据
        VoucherService.create(
            self.lid,
            "2026-05-05",
            "收到客户软件服务费回款",
            [
                {"account_code": "1002", "account_name": "银行存款", "debit": 20000.0, "credit": 0.0, "summary": "收服务费"},
                {"account_code": "6001", "account_name": "主营业务收入", "debit": 0.0, "credit": 20000.0, "summary": "确认收入"},
            ],
            status="posted",
        )
        VoucherService.create(
            self.lid,
            "2026-05-08",
            "支付五月办公室租金",
            [
                {"account_code": "6602", "account_name": "管理费用", "debit": 4000.0, "credit": 0.0, "summary": "付房租"},
                {"account_code": "1002", "account_name": "银行存款", "debit": 0.0, "credit": 4000.0, "summary": "银行付款"},
            ],
            status="posted",
        )

    def tearDown(self):
        """清理独立知识库临时目录并恢复环境变量。"""
        try:
            self._kb_env.stop()
            self._kb_tmp.cleanup()
        finally:
            super().tearDown()

    def test_01_offline_12_tools_copilot_and_draft_save(self):
        """验证零 LLM_API_KEY 下全部 12 项本地工具路由、互动卡片与一键保存草稿凭证闭环。"""
        with patch.dict(os.environ, {"LLM_API_KEY": "", "OPENAI_API_KEY": ""}, clear=False):
            status = copilot_service.get_engine_status()
            self.assertEqual(status["mode"], "offline")
            self.assertEqual(status["tool_count"], 12)
            self.assertIn("离线", status["label"])
            self.assertEqual(len(copilot_service.get_quick_commands()), 12)

            # 逐一调用全部 12 项工具确认 0 报错且返回真实数据
            all_12_prompts = [
                ("query_account_balance", "查询银行存款 1002 科目余额"),
                ("query_balance_sheet", "查看本期资产负债表"),
                ("query_income_statement", "查看本期利润表和净利润"),
                ("query_cash_flow", "查询本期现金流量表"),
                ("check_trial_balance", "检查试算平衡表是否平衡"),
                ("query_arap_aging", "查询应收应付账龄分布"),
                ("query_draft_vouchers", "查一下本期有哪些未过账草稿凭证"),
                ("query_invoice_summary", "汇总本期发票台账和税额汇总"),
                ("query_bank_reconciliation", "查看银行对账未达项状态"),
                ("search_vouchers", "搜索金额大于 1000 元的凭证"),
                ("analyze_financial_risks", "做一次全面财务风险体检"),
                ("search_knowledge", "增值税一般纳税人税率是多少"),
            ]
            for expected_tool, prompt in all_12_prompts:
                res = copilot_service.chat(self.lid, 2026, 5, prompt)
                self.assertEqual(res["mode"], "offline", prompt)
                self.assertIn(expected_tool, res["tools_used"], f"意图路由未命中 {expected_tool}: {res['tools_used']}")
                self.assertTrue(res["reply"], prompt)
                self.assertGreaterEqual(len(res["action_cards"]), 1, prompt)

            # 自然语言生成平衡凭证草稿并一键入库为 draft
            gen_res = copilot_service.chat(self.lid, 2026, 5, "支付云服务托管费 3600 元，帮我生成凭证")
            self.assertIn("build_voucher_draft", gen_res["tools_used"])
            draft_card = gen_res["action_cards"][0]
            self.assertEqual(draft_card["type"], "voucher_draft")
            self.assertTrue(draft_card["balanced"])
            self.assertAlmostEqual(draft_card["total_debit"], 3600.0, places=2)

            saved = copilot_service.save_draft_voucher_from_card(self.lid, draft_card)
            self.assertTrue(saved["voucher_no"].startswith("PZ"))
            self.assertEqual(saved["status"], "draft")
            self.assertAlmostEqual(saved["total_debit"], 3600.0, places=2)

    def test_02_red_seal_detection_verified_and_mismatch(self):
        """验证轻量红章 HSV 检测与文字核验（合规红章 verified vs 错销方红章 mismatch）。"""
        base_img = _render_vat_invoice_pil(
            invoice_no="26312000000665544332",
            seller_name="上海星河云计算有限公司",
            seller_tax="91310115MA1K998877",
        )
        ok_sealed = _stamp_red_seal_on_invoice(
            base_img,
            company_text="上海星河云计算有限公司",
            tax_no="91310115MA1K998877",
        )
        bad_sealed = _stamp_red_seal_on_invoice(
            base_img,
            company_text="广州虚假商贸有限公司",
            tax_no="91440101MA99998888",
        )
        ok_bytes = _pil_to_bytes(ok_sealed, "PNG")
        bad_bytes = _pil_to_bytes(bad_sealed, "PNG")
        base_img.close()
        ok_sealed.close()
        bad_sealed.close()

        with patch.dict(os.environ, {"OPENAI_API_KEY": "", "LLM_API_KEY": "", "LLM_VLM_API_KEY": ""}, clear=False):
            # 1) 合规红章核验通过
            seal_ok = detect_and_read_seal(ok_bytes, expected_seller="上海星河云计算有限公司", expected_tax_no="91310115MA1K998877")
            self.assertTrue(seal_ok["has_seal"])
            self.assertTrue(seal_ok["seal_verified"], f"合规红章应核验通过: {seal_ok}")
            self.assertEqual(seal_ok["seal_status"], "verified")

            # 2) 错销方/错税号红章触发 mismatch 预警
            seal_bad = detect_and_read_seal(bad_bytes, expected_seller="上海星河云计算有限公司", expected_tax_no="91310115MA1K998877")
            self.assertTrue(seal_bad["has_seal"])
            self.assertFalse(seal_bad["seal_verified"], f"错销方红章必须判为不符: {seal_bad}")
            self.assertEqual(seal_bad["seal_status"], "mismatch")
            self.assertTrue(seal_bad["seal_warning"])

            # 3) 对话内直接上传带红章发票图 -> 自动产出含 seal_info 与 Few-Shot 推荐的 voucher_draft 卡片
            chat_doc = copilot_service.process_chat_document(self.lid, "sealed_vat.png", ok_bytes)
            self.assertEqual(chat_doc["doc_kind"], "invoice")
            card = chat_doc["action_cards"][0]
            self.assertEqual(card["type"], "voucher_draft")
            self.assertTrue(card["seal_info"]["has_seal"])
            self.assertEqual(card["seal_info"]["seal_status"], "verified")

    def test_03_few_shot_learning_and_ai_repository_dynamic_path(self):
        """验证 ai_repository 动态 DB_PATH 修复、只读保护、规则计数与账套 Few-Shot 历史凭证学习。"""
        # 1) 确认 _get_db_path() 精确指向隔离临时库而非生产 finance_v2.db
        resolved_db = _get_db_path()
        self.assertEqual(os.path.abspath(resolved_db), os.path.abspath(self.db_path))
        rows = AiRepository.query_db("SELECT COUNT(*) AS cnt FROM ledgers")
        self.assertGreaterEqual(rows[0]["cnt"], 1)
        with self.assertRaises(PermissionError):
            AiRepository.query_db("DELETE FROM vouchers")

        # 2) 构造 3 笔同销方已过账历史凭证（均计入 6601 销售费用 / 1002 银行存款）
        for day in (10, 12, 14):
            VoucherService.create(
                self.lid,
                f"2026-05-{day:02d}",
                "推广投放费 - 杭州智算数据科技有限公司",
                [
                    {"account_code": "6601", "account_name": "销售费用", "debit": 2500.0, "credit": 0.0, "summary": "信息流推广"},
                    {"account_code": "1002", "account_name": "银行存款", "debit": 0.0, "credit": 2500.0, "summary": "网银支付"},
                ],
                status="posted",
            )

        mem = learn_from_posted_vouchers(self.lid)
        self.assertGreaterEqual(mem["vouchers_scanned"], 5)
        self.assertGreaterEqual(mem["patterns_learned"], 1)

        rec = recommend_accounts_for_document(
            self.lid,
            seller_name="杭州智算数据科技有限公司",
            summary="信息流广告投放费",
            amount=3000.0,
            invoice_type="input",
        )
        self.assertEqual(rec["match_source"], "history_few_shot")
        self.assertGreaterEqual(rec["match_count"], 3)
        self.assertEqual(rec["debit_code"], "6601")
        self.assertEqual(rec["credit_code"], "1002")
        self.assertGreaterEqual(rec["confidence"], 0.85)

        examples = get_few_shot_examples(self.lid, "杭州智算数据科技有限公司 推广", top_k=3)
        self.assertGreaterEqual(len(examples), 1)
        self.assertIn("杭州智算数据科技有限公司", examples[0]["description"])

        # 3) 激活 ai_rules_complex 并验证匹配命中自动递增 usage_count
        repo = AiRepository()
        run_async(repo.init_builtin_rules())
        rule_rec = recommend_accounts_for_document(self.lid, summary="采购钢材含运费 8000 元", amount=8000.0)
        self.assertEqual(rule_rec["match_source"], "rule")
        self.assertGreaterEqual(rule_rec["match_count"], 1)

    def test_04_scanned_bank_statement_pdf_table_extraction(self):
        """验证 0 文字层扫描版多行银行流水 PDF 表格抽取与一键导入银行对账单。"""
        bank_pdf = _render_scanned_bank_statement_pdf()
        raw_txt = "".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(bank_pdf)).pages).strip()
        self.assertEqual(raw_txt, "", "扫描银行流水测试 PDF 必须不含文字层")

        res = extract_bank_statement_table("cmb_202605_statement.pdf", bank_pdf)
        self.assertEqual(res["format"], "pdf_scan")
        self.assertEqual(res["row_count"], 4, f"应精准抽出 4 笔流水: {res}")
        self.assertGreaterEqual(res["confidence"], 0.85)
        self.assertAlmostEqual(res["total_income"], 30000.0, places=2)
        self.assertAlmostEqual(res["total_expense"], 9700.0, places=2)
        self.assertEqual(res["rows"][0]["date"], "2026-05-02")
        self.assertAlmostEqual(res["rows"][0]["income"], 18000.0, places=2)
        self.assertAlmostEqual(res["rows"][1]["expense"], 6500.0, places=2)

        # 验证抽取结果可直接映射导入 AccountService.import_bank_statement
        bank_acct = AccountService.create_bank_account(
            self.lid, bank_name="招商银行", account_no="755901234510801", account_name="烧机科技基本户",
        )
        bank_id = int(bank_acct["id"])
        import_rows = [
            {
                "statement_date": r["date"],
                "transaction_date": r["date"],
                "summary": f"{r['summary']} {r['counterparty']}".strip(),
                "debit": int(round(r["income"] * 100)),
                "credit": int(round(r["expense"] * 100)),
                "reference_no": r.get("reference_no") or "",
            }
            for r in res["rows"]
        ]
        imported = AccountService.import_bank_statement(self.lid, bank_id, import_rows)
        self.assertEqual(imported, 4)

    def test_05_doc_to_markdown_and_hybrid_bm25_long_pdf_rag(self):
        """验证 3 页长制度 PDF 转 Markdown（页码锚点）、长文档切片与精确页码溯源 Hybrid BM25 检索。"""
        policy_pdf = _render_three_page_policy_pdf()
        md_res = doc_to_markdown("company_policy.pdf", policy_pdf)
        self.assertEqual(md_res["page_count"], 3)
        self.assertIn("<!-- page: 1 -->", md_res["markdown"])
        self.assertIn("<!-- page: 2 -->", md_res["markdown"])
        self.assertIn("<!-- page: 3 -->", md_res["markdown"])
        self.assertGreater(len(md_res["markdown"]), 3500)

        imp = knowledge_service.import_document(
            "company_policy.pdf", policy_pdf, ledger_id=self.lid, category="企业制度",
        )
        self.assertEqual(imp["page_count"], 3)
        self.assertGreaterEqual(imp["chunk_count"], 8)

        # 检索第 2 页差旅住宿上限条款
        hits_p2 = knowledge_service.search("一线城市差旅住宿每晚补贴上限多少", limit=3, ledger_id=self.lid)
        self.assertGreaterEqual(len(hits_p2), 1)
        self.assertEqual(hits_p2[0]["page"], 2)
        self.assertEqual(hits_p2[0]["citation"], "[来源: company_policy · 第2页]")
        self.assertIn("650", hits_p2[0]["content"])

        # 检索第 3 页云算力采购双签条款
        hits_p3 = knowledge_service.search("研发项目云算力采购超过五万需要谁双签审批", limit=3, ledger_id=self.lid)
        self.assertGreaterEqual(len(hits_p3), 1)
        self.assertEqual(hits_p3[0]["page"], 3)
        self.assertEqual(hits_p3[0]["citation"], "[来源: company_policy · 第3页]")
        self.assertIn("CTO", hits_p3[0]["content"])

        # 对话内上传合同/制度 PDF 并连续追问溯源
        with patch.dict(os.environ, {"LLM_API_KEY": "", "OPENAI_API_KEY": ""}, clear=False):
            doc_resp = copilot_service.process_chat_document(self.lid, "company_policy.pdf", policy_pdf)
            self.assertEqual(doc_resp["doc_kind"], "document")
            self.assertIsNotNone(doc_resp["doc_context"])
            qa_resp = copilot_service.chat(
                self.lid, 2026, 5, "这份制度文档里一线城市住宿上限是多少？", doc_context=doc_resp["doc_context"],
            )
            self.assertIn("650", qa_resp["reply"])
            self.assertTrue(any(c["page"] == 2 for c in qa_resp["citations"]))

    def test_06_confidence_gated_vlm_fusion_and_anthropic_messages_api(self):
        """验证现代 Anthropic /v1/messages（含 tool_use）与 Phase 3 置信度门控 VLM 融合（>=0.85 跳过 vs <0.85 触发）。"""
        vlm_calls: list[dict] = []
        anth_calls: list[dict] = []

        class _MockAiGatewayHandler(BaseHTTPRequestHandler):
            """本地 Mock AI 网关：同时模拟 Anthropic /v1/messages 与 OpenAI 兼容 VLM 视觉端点。"""

            def log_message(self, format, *args):
                """静默关闭控制台请求日志。"""
                return

            def do_POST(self):
                """校验路径/头并返回结构化 tool_use 或 VLM 发票 JSON 响应。"""
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if self.path.endswith("/v1/messages"):
                    anth_calls.append({"path": self.path, "api_key": self.headers.get("x-api-key"), "body": body})
                    resp_obj = {
                        "id": "msg_test_001",
                        "type": "message",
                        "role": "assistant",
                        "content": [
                            {"type": "text", "text": "正在查询利润表"},
                            {"type": "tool_use", "id": "toolu_1", "name": "query_income_statement", "input": {}},
                        ],
                        "usage": {"input_tokens": 120, "output_tokens": 35},
                        "stop_reason": "tool_use",
                    }
                    raw = json.dumps(resp_obj, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                if self.path.endswith("/chat/completions"):
                    vlm_calls.append({"path": self.path, "body": body})
                    vlm_json = json.dumps({
                        "invoice_no": "26312000000886655443",
                        "invoice_date": "2026-05-12",
                        "seller_name": "上海星河云计算有限公司",
                        "seller_tax_no": "91310115MA1K998877",
                        "buyer_name": "烧机科技有限公司",
                        "total_amount": 10000.00,
                        "tax_amount": 600.00,
                        "total_with_tax": 10600.00,
                        "invoice_category": "电子发票（增值税专用发票）",
                    }, ensure_ascii=False)
                    resp_obj = {"choices": [{"message": {"content": vlm_json}}]}
                    raw = json.dumps(resp_obj, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                self.send_response(404)
                self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), _MockAiGatewayHandler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            # 1) 验证现代 Anthropic /v1/messages + tool_use 解析
            with patch.dict(os.environ, {
                "LLM_PROVIDER": "anthropic",
                "LLM_API_KEY": "sk-ant-test-key",
                "LLM_BASE_URL": f"http://127.0.0.1:{port}",
                "LLM_MODEL": "claude-3-5-sonnet-latest",
            }, clear=False):
                anth_resp = llm_service.chat(
                    [{"role": "system", "content": "财务助手"}, {"role": "user", "content": "查利润表"}],
                    tools=[{"type": "function", "function": {"name": "query_income_statement", "description": "利润表", "parameters": {"type": "object", "properties": {}}}}],
                )
            self.assertEqual(len(anth_calls), 1)
            self.assertTrue(anth_calls[0]["path"].endswith("/v1/messages"))
            self.assertEqual(anth_calls[0]["api_key"], "sk-ant-test-key")
            self.assertEqual(anth_resp["tool_calls"][0]["function"], "query_income_statement")

            # 2) Phase 3 置信度门控：>=0.85 高置信离线 PP-OCR 必须跳过 VLM（0 Token 直出）
            inv_img = _render_vat_invoice_pil()
            png_bytes = _pil_to_bytes(inv_img, "PNG")
            inv_img.close()

            vlm_env = {
                "LLM_VLM_API_KEY": "sk-vlm-test",
                "LLM_VLM_PROVIDER": "openai",
                "LLM_VLM_BASE_URL": f"http://127.0.0.1:{port}/v1",
                "LLM_VLM_MODEL": "qwen-vl-max",
                "NIVO_OCR_VISION_FALLBACK": "low_conf",
                "NIVO_PADDLEOCR_VL_URL": "",
            }
            with patch.dict(os.environ, vlm_env, clear=False):
                res_high = parse_einvoice_bytes("clear_vat.png", png_bytes, ledger_id=self.lid)
                self.assertGreaterEqual(res_high["ocr_confidence"], 0.85)
                self.assertEqual(res_high["ocr_fusion_source"], "offline_ppocr")
                self.assertFalse(res_high["vlm_fusion_triggered"])
                self.assertEqual(len(vlm_calls), 0, "高置信 >=0.85 不应调用云端 VLM")

                # 3) Phase 3 置信度门控：<0.85 低置信模糊图必须触发 VLM 融合补强
                low_conf_stub = {
                    "invoice_no": "26312000000886655443",
                    "invoice_code": "",
                    "invoice_date": "2026-05-12",
                    "seller_name": "",
                    "seller_tax_no": "",
                    "buyer_name": "烧机科技有限公司",
                    "buyer_tax_no": "91310101MA1K112233",
                    "total_amount": 10000.0,
                    "tax_amount": 600.0,
                    "total_with_tax": 10600.0,
                    "invoice_category": "纸质/扫描增值税发票",
                    "deductible_tax": True,
                    "items": [],
                    "remark": "",
                    "needs_manual_fill": False,
                    "ocr_engine": "PaddleOCR (PP-OCRv4 ONNX)",
                    "ocr_confidence": 0.71,
                    "field_confidences": {"invoice_no": 0.92, "invoice_date": 0.90, "total_amount": 0.72, "total_with_tax": 0.74},
                    "ocr_warnings": ["未识别到销售方名称，请手动补充"],
                    "ocr_elapsed_ms": 120.0,
                    "rotated_angle": 0,
                }
                with patch("app.services.einvoice_parser.extract_invoice_fields_spatial", return_value=low_conf_stub):
                    res_fused = parse_einvoice_bytes("blurry_vat.png", png_bytes, ledger_id=self.lid)
                self.assertEqual(len(vlm_calls), 1, "低置信 <0.85 必须触发一次 VLM 融合复核")
                self.assertEqual(res_fused["ocr_fusion_source"], "ppocr_vlm_fusion")
                self.assertTrue(res_fused["vlm_fusion_triggered"])
                self.assertEqual(res_fused["parse_source"], "paddleocr_plus_vision")
                self.assertEqual(res_fused["seller_name"], "上海星河云计算有限公司")
        finally:
            server.shutdown()
            server.server_close()
            th.join(timeout=2.0)

    def test_07_twelve_rule_deep_risk_analysis(self):
        """验证 12 项深度财务风险体检全结构化字段与新增草稿/红章/往来集中度规则精准命中。"""
        # 制造 5 张未过账草稿凭证 -> 触发 DRAFT_VOUCHER_BACKLOG
        for idx in range(5):
            VoucherService.create(
                self.lid,
                f"2026-05-1{idx}",
                f"待审核草稿测试 {idx}",
                [
                    {"account_code": "6602", "account_name": "管理费用", "debit": 100.0, "credit": 0.0, "summary": "草稿"},
                    {"account_code": "1002", "account_name": "银行存款", "debit": 0.0, "credit": 100.0, "summary": "草稿"},
                ],
                status="draft",
            )
        # 制造单一往来户集中度 >60% 的应收账单 -> 触发 COUNTERPARTY_CONCENTRATION_HIGH
        cp_big = CounterpartyService.create(self.lid, code="C_BIG", name="大客户集中测试有限公司", role_type="customer")
        cp_small = CounterpartyService.create(self.lid, code="C_SM", name="小客户测试有限公司", role_type="customer")
        ArApService.create_bill(self.lid, counterparty_id=cp_big["id"], bill_type="receivable", bill_date="2026-05-01", due_date="2026-06-01", total_amount_fen=9000000)
        ArApService.create_bill(self.lid, counterparty_id=cp_small["id"], bill_type="receivable", bill_date="2026-05-01", due_date="2026-06-01", total_amount_fen=1000000)

        rep = analysis_service.analyze_period(
            self.lid, 2026, 5,
            seal_issues=[{"seal_warning": "发票 263100000001 红章销方与票面不符"}],
        )
        self.assertEqual(rep["rules_checked"], 12)
        codes = {a["code"] for a in rep["anomalies"]}
        self.assertIn("DRAFT_VOUCHER_BACKLOG", codes)
        self.assertIn("INVOICE_SEAL_RISK", codes)
        self.assertIn("COUNTERPARTY_CONCENTRATION_HIGH", codes)
        for item in rep["anomalies"]:
            for req in ("code", "severity", "level", "title", "detail", "suggestion", "metric_value"):
                self.assertIn(req, item)

    def test_08_real_subprocess_mcp_stdio_roundtrip_and_security(self):
        """实测独立子进程 MCP JSON-RPC 2.0 stdio 往返（账套隔离、默认只读保护、开启草稿写与结账期硬锁）。"""
        # 先在 2026-03 记账并结账，用于验证 MCP 写入严格受已结账硬锁保护
        VoucherService.create(
            self.lid,
            "2026-03-10",
            "三月收入用于MCP结账锁校验",
            [
                {"account_code": "1002", "account_name": "银行存款", "debit": 5000.0, "credit": 0.0, "summary": "收款"},
                {"account_code": "6001", "account_name": "主营业务收入", "debit": 0.0, "credit": 5000.0, "summary": "收入"},
            ],
            status="posted",
        )
        close_vno = LedgerService.close_period(self.lid, 2026, 3)
        self.assertTrue(close_vno)

        def _run_mcp_session(env_overrides: dict, requests: list[dict]) -> list[dict]:
            """启动真实子进程 scripts/nivo_mcp_server.py 并执行 JSON-RPC stdio 往返。"""
            env = dict(os.environ)
            env.update({
                "PYTHONPATH": f"{_ROOT};{_ROOT / '.pip-packages'}",
                "PYTHONUTF8": "1",
                "NIVO_DB_PATH": self.db_path,
                "DATABASE_URL": f"sqlite+aiosqlite:///{self.db_path.replace(os.sep, '/')}",
                "NIVO_KB_DIR": self._kb_tmp.name,
                "NIVO_MCP_LEDGER_ID": str(self.lid),
            })
            env.update(env_overrides)
            stdin_payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in requests) + "\n"
            proc = subprocess.Popen(
                [sys.executable, "-B", str(_ROOT / "scripts" / "nivo_mcp_server.py")],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                env=env,
            )
            try:
                out, err = proc.communicate(input=stdin_payload, timeout=30)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
            self.assertEqual(proc.returncode, 0, f"MCP 子进程非零退出: stderr={err}")
            return [json.loads(line) for line in out.splitlines() if line.strip()]

        # ── 会话 1：默认只读安全门禁（NIVO_MCP_ALLOW_DRAFT_WRITE=0） ──
        ro_resps = _run_mcp_session(
            {"NIVO_MCP_ALLOW_DRAFT_WRITE": "0"},
            [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "ping"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "nivo_query_financial_summary", "arguments": {"year": 2026, "month": 5}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "nivo_query_financial_summary", "arguments": {"ledger_id": 999, "year": 2026, "month": 5}}},
                {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "nivo_create_draft_voucher", "arguments": {
                    "date": "2026-05-18",
                    "description": "默认只读应拒绝写入",
                    "entries": [
                        {"account_code": "6602", "account_name": "管理费用", "debit": 100.0, "credit": 0.0},
                        {"account_code": "1002", "account_name": "银行存款", "debit": 0.0, "credit": 100.0},
                    ],
                }}},
            ],
        )
        by_id = {r["id"]: r for r in ro_resps}
        self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], "nivo-finance-mcp")
        self.assertEqual(by_id[2]["result"], {})
        ro_tool_names = [t["name"] for t in by_id[3]["result"]["tools"]]
        self.assertEqual(len(ro_tool_names), 6)
        self.assertNotIn("nivo_create_draft_voucher", ro_tool_names)
        self.assertFalse(by_id[4]["result"]["isError"])
        # 跨账套访问 ledger_id=999 必须拒绝
        self.assertTrue(by_id[5]["result"]["isError"])
        self.assertIn("账套隔离", by_id[5]["result"]["content"][0]["text"])
        # 默认只读直接调写工具必须拒绝
        self.assertTrue(by_id[6]["result"]["isError"])
        self.assertIn("只读", by_id[6]["result"]["content"][0]["text"])

        # ── 会话 2：显式开启受控草稿写（NIVO_MCP_ALLOW_DRAFT_WRITE=1）+ 结账期硬锁校验 ──
        rw_resps = _run_mcp_session(
            {"NIVO_MCP_ALLOW_DRAFT_WRITE": "1"},
            [
                {"jsonrpc": "2.0", "id": 10, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "nivo_create_draft_voucher", "arguments": {
                    "date": "2026-05-18",
                    "description": "MCP 受控草稿测试凭证",
                    "entries": [
                        {"account_code": "6602", "account_name": "管理费用", "debit": 280.0, "credit": 0.0, "summary": "办公费"},
                        {"account_code": "1002", "account_name": "银行存款", "debit": 0.0, "credit": 280.0, "summary": "银行付款"},
                    ],
                }}},
                {"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {"name": "nivo_create_draft_voucher", "arguments": {
                    "date": "2026-03-18",
                    "description": "尝试向已结账三月写草稿",
                    "entries": [
                        {"account_code": "6602", "account_name": "管理费用", "debit": 150.0, "credit": 0.0},
                        {"account_code": "1002", "account_name": "银行存款", "debit": 0.0, "credit": 150.0},
                    ],
                }}},
            ],
        )
        rw_by_id = {r["id"]: r for r in rw_resps}
        rw_tool_names = [t["name"] for t in rw_by_id[10]["result"]["tools"]]
        self.assertIn("nivo_create_draft_voucher", rw_tool_names)
        # 开放期间创建成功且强制为 draft 状态
        self.assertFalse(rw_by_id[11]["result"]["isError"])
        created_payload = json.loads(rw_by_id[11]["result"]["content"][0]["text"])
        self.assertEqual(created_payload["status"], "draft")
        self.assertTrue(created_payload["voucher_no"].startswith("PZ"))
        # 已结账 2026-03 期间必须被硬锁拦截
        self.assertTrue(rw_by_id[12]["result"]["isError"])
        self.assertIn("已结账", rw_by_id[12]["result"]["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
