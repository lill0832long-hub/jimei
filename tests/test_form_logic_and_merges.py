"""表单逻辑校验与合并板块路由回归测试（独立临时 SQLite，绝不触碰生产库）"""
import os
import unittest

from tests.test_cross_form_burnin import IsolatedBurnInTestCase
from app.services import (
    CurrencyService,
    FixedAssetService,
    ReportService,
    TaxService,
    VoucherService,
)
from app.components.ui_helpers import _MERGED_PAGE_ALIASES, _bottom_items, _nav_groups


class FormValidationLogicTests(IsolatedBurnInTestCase):
    """验证各业务表单的核心防错与边界校验逻辑"""

    def test_voucher_validation_rules_and_direct_post(self):
        lid = self._bootstrap_ledger("表单校验账套")

        # 1. 空日期 / 非法日期格式被拒
        with self.assertRaises(ValueError):
            VoucherService.create(
                lid, "2026/05/01", "非法日期",
                [
                    {"account_code": "1001", "account_name": "库存现金", "debit": 100, "credit": 0},
                    {"account_code": "1002", "account_name": "银行存款", "debit": 0, "credit": 100},
                ],
            )

        # 2. 负数金额被拒
        with self.assertRaises(ValueError):
            VoucherService.create(
                lid, "2026-05-01", "负数测试",
                [
                    {"account_code": "1001", "account_name": "库存现金", "debit": -100, "credit": 0},
                    {"account_code": "1002", "account_name": "银行存款", "debit": 0, "credit": -100},
                ],
            )

        # 3. 同一分录同时填借贷被拒
        with self.assertRaises(ValueError):
            VoucherService.create(
                lid, "2026-05-01", "双向同行测试",
                [
                    {"account_code": "1001", "account_name": "库存现金", "debit": 100, "credit": 100},
                    {"account_code": "1002", "account_name": "银行存款", "debit": 0, "credit": 0},
                ],
            )

        # 4. 全零平衡凭证被拒
        with self.assertRaises(ValueError):
            VoucherService.create(
                lid, "2026-05-01", "全零测试",
                [
                    {"account_code": "1001", "account_name": "库存现金", "debit": 0, "credit": 0},
                    {"account_code": "1002", "account_name": "银行存款", "debit": 0, "credit": 0},
                ],
            )

        # 5. 单条分录被拒
        with self.assertRaises(ValueError):
            VoucherService.create(
                lid, "2026-05-01", "单条分录",
                [{"account_code": "1001", "account_name": "库存现金", "debit": 100, "credit": 0}],
            )

        # 6. 合法草稿创建 → 编辑通过 → 一步审核并过账 → 已过账不可再编辑
        created = VoucherService.create(
            lid, "2026-05-02", "提现备用金",
            [
                {"account_code": "1001", "account_name": "库存现金", "debit": 2000, "credit": 0},
                {"account_code": "1002", "account_name": "银行存款", "debit": 0, "credit": 2000},
            ],
            status="draft",
        )
        vno = getattr(created, "voucher_no", None) or str(created)
        VoucherService.update(
            vno, date_str="2026-05-03", description="提现备用金(修改)",
            entries=[
                {"account_code": "1001", "account_name": "库存现金", "debit": 2500, "credit": 0},
                {"account_code": "1002", "account_name": "银行存款", "debit": 0, "credit": 2500},
            ],
            ledger_id=lid,
        )
        VoucherService.approve_and_post(lid, vno)
        detail = VoucherService.get_detail(lid, vno)
        self.assertEqual(detail["status"], "posted")
        self.assertAlmostEqual(detail["total_debit"], 2500.0, places=2)

        with self.assertRaises(PermissionError):
            VoucherService.update(vno, description="篡改已过账", ledger_id=lid)

    def test_scheduled_cron_validation(self):
        lid = self._bootstrap_ledger("定时任务账套")
        tpl = VoucherService.create_template(
            lid, "测试模板", "desc",
            [
                {"account_code": "1001", "account_name": "库存现金", "debit": 100, "credit": 0},
                {"account_code": "1002", "account_name": "银行存款", "debit": 0, "credit": 100},
            ],
        )
        with self.assertRaises(ValueError):
            VoucherService.add_scheduled(lid, name="非法Cron", cron_expression="0 0 1 *", template_id=tpl["id"])
        with self.assertRaises(ValueError):
            VoucherService.add_scheduled(lid, name="含非法字符", cron_expression="0 0 1 * abc", template_id=tpl["id"])
        sched = VoucherService.add_scheduled(lid, name="每月1日自动生成", cron_expression="0 0 1 * *", template_id=tpl["id"])
        self.assertEqual(sched["cron_expression"], "0 0 1 * *")

    def test_fixed_asset_and_tax_and_currency_bounds(self):
        lid = self._bootstrap_ledger("边界校验账套")

        # 固定资产：原值<=0 / 年限<=0 / 残值率>=1 / 负处置收入 均被拒
        with self.assertRaises(ValueError):
            FixedAssetService.create(lid, "FA-1", "服务器", 0, 36)
        with self.assertRaises(ValueError):
            FixedAssetService.create(lid, "FA-1", "服务器", 100000, 0)
        with self.assertRaises(ValueError):
            FixedAssetService.create(lid, "FA-1", "服务器", 100000, 36, residual_rate=1.0)
        asset = FixedAssetService.create(lid, "FA-1", "服务器", 100000, 36, residual_rate=0.05)
        with self.assertRaises(ValueError):
            FixedAssetService.dispose(asset.id, "出售", proceeds=-500)

        # 增值税：税率 > 1 或 < 0 或空名称被拒
        with self.assertRaises(ValueError):
            TaxService.set_config(lid, "general", 13)
        with self.assertRaises(ValueError):
            TaxService.add_rate(lid, -0.05, "负税率")
        with self.assertRaises(ValueError):
            TaxService.add_rate(lid, 0.06, "   ")
        TaxService.set_config(lid, "general", 0.13)
        TaxService.add_rate(lid, 0.06, "现代服务6%")

        # 多币种：非法币种代码 / 同币种汇率 / 非正汇率 被拒
        with self.assertRaises(ValueError):
            CurrencyService.create_currency("123", "非法币种")
        with self.assertRaises(ValueError):
            CurrencyService.add_rate("CNY", "CNY", 1.0)
        with self.assertRaises(ValueError):
            CurrencyService.add_rate("USD", "CNY", 0)
        CurrencyService.create_currency("GBP", "英镑", "£")
        CurrencyService.add_rate("GBP", "CNY", 9.15)

    def test_period_compare_honors_months_param(self):
        lid = self._bootstrap_ledger("期间对比账套")
        inc6 = ReportService.get_period_compare_income(lid, 2026, 6, months=6)
        bs6 = ReportService.get_period_compare_balance(lid, 2026, 6, months=6)
        self.assertEqual(len(inc6["periods"]), 6)
        self.assertEqual(len(bs6["periods"]), 6)


class ModuleMergeStructureTests(unittest.TestCase):
    """验证板块合并后的导航精简、零重复与向后兼容别名"""

    def test_sidebar_streamlined_and_no_duplicates(self):
        all_keys = [k for g in _nav_groups for k, _, _ in g["items"]] + [k for k, _, _ in _bottom_items]
        self.assertEqual(len(all_keys), len(set(all_keys)), "侧边栏存在重复页面 key")
        self.assertIn("counterparties", all_keys, "侧边栏应包含客户与往来工作台")
        self.assertEqual(len(all_keys), 17, f"合并并新增客户与往来后应为 17 个精炼入口，实际 {len(all_keys)}")

    def test_legacy_aliases_target_valid_sidebar_hubs(self):
        sidebar_keys = {k for g in _nav_groups for k, _, _ in g["items"]} | {k for k, _, _ in _bottom_items}
        for legacy_key, (hub_key, subtab) in _MERGED_PAGE_ALIASES.items():
            self.assertIn(hub_key, sidebar_keys, f"别名 {legacy_key} 指向的合并工作台 {hub_key} 不在侧边栏中")
            self.assertTrue(bool(subtab), f"别名 {legacy_key} 缺少目标子标签页")

    def test_no_broken_pdf_helper_references(self):
        base = os.path.dirname(os.path.dirname(__file__))
        for rel in ("app/pages/import_export.py", "app/pages/cash_flow_statement.py"):
            with open(os.path.join(base, rel), encoding="utf-8") as f:
                content = f.read()
            self.assertNotIn("_build_pdf(", content, f"{rel} 仍包含未定义的 _build_pdf 调用")


if __name__ == "__main__":
    unittest.main()
