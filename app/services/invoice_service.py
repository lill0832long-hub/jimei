"""发票业务工作流：本地核验、风险分析、凭证生成与关联。"""
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re

from app.repository import invoice_repository as _inv_repo_mod
from app.repository.invoice_repository import InvoiceRepository
from app.services._cache import (
    begin_cache_read,
    get_ledger_cached,
    run_async_write,
    set_ledger_cached,
)
from app.services._utils import run_async, to_dict


_invoice_repo = InvoiceRepository()
_INV_MODS = (_inv_repo_mod,)
_MONEY_QUANT = Decimal("0.01")
_STANDARD_TAX_RATES = (Decimal("0"), Decimal("1"), Decimal("3"), Decimal("5"), Decimal("6"), Decimal("9"), Decimal("13"))
_SEVERITY_SCORE = {"high": 40, "medium": 15, "low": 5}


class InvoiceService:
    """发票领域服务，保持页面与数据访问逻辑解耦。"""

    @staticmethod
    def _money(value) -> Decimal:
        """使用 Decimal 四舍五入将金额统一量化为两位小数，避免浮点精度误差。"""
        try:
            return Decimal(str(value or 0)).quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP)
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError(f"金额格式不正确: {value}") from exc

    @staticmethod
    def _normalize_payload(payload: dict) -> dict:
        """标准化并校验发票入参字段（类型、号码、税额与价税合计勾稽关系）。"""
        normalized = dict(payload)
        normalized["invoice_type"] = str(payload.get("invoice_type") or "").strip().lower()
        normalized["invoice_code"] = str(payload.get("invoice_code") or "").strip() or None
        normalized["invoice_no"] = re.sub(r"\s+", "", str(payload.get("invoice_no") or "")).upper()
        normalized["invoice_date"] = str(payload.get("invoice_date") or "").strip() or None

        net_amount = InvoiceService._money(payload.get("total_amount"))
        tax_amount = InvoiceService._money(payload.get("tax_amount"))
        gross_raw = payload.get("total_with_tax")
        gross_amount = InvoiceService._money(gross_raw)
        if gross_raw in (None, "") or (gross_amount == 0 and (net_amount or tax_amount)):
            gross_amount = (net_amount + tax_amount).quantize(_MONEY_QUANT)

        normalized["total_amount"] = float(net_amount)
        normalized["tax_amount"] = float(tax_amount)
        normalized["total_with_tax"] = float(gross_amount)
        normalized["status"] = str(payload.get("status") or "unverified").strip().lower()
        if payload.get("counterparty_id") not in (None, ""):
            normalized["counterparty_id"] = int(payload["counterparty_id"])
        return normalized

    @staticmethod
    def analyze_payload(
        invoice: dict,
        duplicate_count: int = 0,
        linked_voucher_count: int = 0,
    ) -> dict:
        """对发票执行确定性的本地一致性和异常规则检查。"""
        payload = InvoiceService._normalize_payload(invoice)
        issues = []

        def add_issue(code: str, severity: str, message: str, field: str = None):
            """向发票规则检查结果列表追加一条结构化异常提示。"""
            issues.append({
                "code": code,
                "severity": severity,
                "message": message,
                "field": field,
            })

        invoice_type = payload.get("invoice_type")
        invoice_no = payload.get("invoice_no")
        net_amount = InvoiceService._money(payload.get("total_amount"))
        tax_amount = InvoiceService._money(payload.get("tax_amount"))
        gross_amount = InvoiceService._money(payload.get("total_with_tax"))

        if invoice_type not in {"input", "output"}:
            add_issue("invalid_type", "high", "发票类型必须为进项或销项", "invoice_type")
        if not invoice_no:
            add_issue("missing_number", "high", "发票号码不能为空", "invoice_no")
        elif not re.fullmatch(r"[A-Z0-9-]{8,32}", invoice_no):
            add_issue("number_format", "medium", "发票号码格式异常，请复核", "invoice_no")

        if net_amount <= 0:
            add_issue("invalid_net_amount", "high", "不含税金额必须大于 0", "total_amount")
        if tax_amount < 0:
            add_issue("negative_tax", "high", "税额不能为负数", "tax_amount")
        if gross_amount <= 0:
            add_issue("invalid_gross_amount", "high", "价税合计必须大于 0", "total_with_tax")
        if abs(gross_amount - net_amount - tax_amount) > Decimal("0.02"):
            add_issue(
                "amount_mismatch",
                "high",
                "价税合计与不含税金额、税额不一致",
                "total_with_tax",
            )

        if duplicate_count > 0:
            add_issue("duplicate_invoice", "high", f"同一账套已存在 {duplicate_count} 张相同号码发票", "invoice_no")
        if linked_voucher_count > 1:
            add_issue("multiple_vouchers", "medium", "该发票关联了多张凭证，请复核重复入账")

        invoice_date = payload.get("invoice_date")
        if invoice_date:
            try:
                parsed_date = datetime.strptime(invoice_date, "%Y-%m-%d").date()
                if parsed_date > date.today() + timedelta(days=1):
                    add_issue("future_date", "medium", "开票日期晚于当前日期", "invoice_date")
                elif parsed_date < date.today() - timedelta(days=3650):
                    add_issue("stale_date", "low", "开票日期距今超过十年", "invoice_date")
            except ValueError:
                add_issue("invalid_date", "high", "开票日期必须使用 YYYY-MM-DD 格式", "invoice_date")
        else:
            add_issue("missing_date", "medium", "缺少开票日期", "invoice_date")

        counterparty_tax_no = (
            payload.get("seller_tax_no") if invoice_type == "input" else payload.get("buyer_tax_no")
        )
        if not str(counterparty_tax_no or "").strip():
            add_issue("missing_tax_no", "medium", "缺少交易对方税号", "seller_tax_no" if invoice_type == "input" else "buyer_tax_no")

        if net_amount > 0 and tax_amount > 0:
            tax_rate = (tax_amount / net_amount * 100).quantize(Decimal("0.01"))
            nearest_rate = min(_STANDARD_TAX_RATES, key=lambda rate: abs(rate - tax_rate))
            if abs(nearest_rate - tax_rate) > Decimal("0.35"):
                add_issue("unusual_tax_rate", "medium", f"推算税率 {tax_rate}% 不在常见税率范围", "tax_amount")

        if payload.get("status") == "cancelled":
            add_issue("cancelled_invoice", "high", "已作废发票不应生成凭证", "status")

        score = min(100, sum(_SEVERITY_SCORE[item["severity"]] for item in issues))
        severities = {item["severity"] for item in issues}
        if "high" in severities:
            risk_level = "high"
        elif "medium" in severities:
            risk_level = "medium"
        elif issues:
            risk_level = "low"
        else:
            risk_level = "none"

        return {
            "risk_level": risk_level,
            "risk_score": score,
            "passed": "high" not in severities,
            "issues": issues,
            "summary": "本地一致性核验通过" if not issues else f"发现 {len(issues)} 项待复核内容",
        }

    @staticmethod
    def get(ledger_id: int, invoice_id: int):
        """在账套隔离范围内查询单张发票详情记录。"""
        return to_dict(run_async(_invoice_repo.get_for_ledger(ledger_id, invoice_id)))

    @staticmethod
    def get_all(ledger_id: int, **filters):
        """按筛选条件查询指定账套的进项/销项发票列表（Core 投影 + 按账套隔离缓存）。"""
        key = tuple(sorted((k, v) for k, v in filters.items()))
        hit, val = get_ledger_cached(ledger_id, "invoice_list", key, repo_modules=_INV_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_invoice_repo.get_dicts_by_ledger(ledger_id, **filters))
        set_ledger_cached(ledger_id, "invoice_list", key, res, repo_modules=_INV_MODS, read_token=read_token)
        return res

    @staticmethod
    def get_summary(ledger_id: int, year: int = None, month: int = None):
        """汇总指定账套及期间内的进销项发票张数、金额与税额统计（按账套隔离缓存）。"""
        key = (year, month)
        hit, val = get_ledger_cached(ledger_id, "invoice_summary", key, repo_modules=_INV_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_invoice_repo.get_summary(ledger_id, year=year, month=month))
        set_ledger_cached(ledger_id, "invoice_summary", key, res, repo_modules=_INV_MODS, read_token=read_token)
        return res

    @staticmethod
    def link_voucher(ledger_id: int, invoice_id: int, voucher_no: str):
        """建立发票记录与对应记账凭证号的业务关联并失效该账套缓存。"""
        return run_async_write(
            _invoice_repo.link_voucher(ledger_id, invoice_id, voucher_no),
            ledger_id=ledger_id,
        )

    @staticmethod
    def get_vouchers(ledger_id: int, invoice_id: int):
        """查询与指定发票已关联的全部记账凭证记录。"""
        return run_async(_invoice_repo.get_vouchers(ledger_id, invoice_id))

    @staticmethod
    def create(ledger_id: int, invoice_type: str, invoice_no: str, **kwargs):
        """校验并登记新发票，自动计算价税合计与校验规则并在落库后精准失效该账套缓存。"""
        payload = InvoiceService._normalize_payload({
            **kwargs,
            "invoice_type": invoice_type,
            "invoice_no": invoice_no,
        })
        duplicates = run_async(_invoice_repo.find_duplicates(
            ledger_id,
            payload["invoice_no"],
            payload.get("invoice_code"),
        ))
        analysis = InvoiceService.analyze_payload(payload, duplicate_count=len(duplicates))
        blocking_issues = [item["message"] for item in analysis["issues"] if item["severity"] == "high"]
        if blocking_issues:
            raise ValueError("；".join(blocking_issues))
        return to_dict(run_async_write(
            _invoice_repo.create(ledger_id=ledger_id, **payload),
            ledger_id=ledger_id,
        ))

    @staticmethod
    def analyze(ledger_id: int, invoice_id: int):
        """对单张发票执行号码、金额税率及重复性等合规规则分析。"""
        invoice = InvoiceService.get(ledger_id, invoice_id)
        if not invoice:
            raise FileNotFoundError(f"发票 {invoice_id} 不存在")
        duplicates = run_async(_invoice_repo.find_duplicates(
            ledger_id,
            invoice.get("invoice_no") or "",
            invoice.get("invoice_code"),
            exclude_id=invoice_id,
        ))
        linked_vouchers = run_async(_invoice_repo.get_vouchers(ledger_id, invoice_id))
        return InvoiceService.analyze_payload(
            invoice,
            duplicate_count=len(duplicates),
            linked_voucher_count=len(linked_vouchers),
        )

    @staticmethod
    def verify(ledger_id: int, invoice_id: int):
        """执行发票核验流程并根据规则检查结果更新核验状态并失效该账套缓存。"""
        analysis = InvoiceService.analyze(ledger_id, invoice_id)
        if analysis["passed"]:
            updated = run_async_write(
                _invoice_repo.update_fields(ledger_id, invoice_id, status="verified"),
                ledger_id=ledger_id,
            )
            if updated is None:
                raise FileNotFoundError(f"发票 {invoice_id} 不存在")
        return {
            **analysis,
            "invoice_id": invoice_id,
            "verified": analysis["passed"],
            "status": "verified" if analysis["passed"] else "unverified",
        }

    @staticmethod
    def build_voucher_entries(
        invoice: dict,
        primary_account_code: str = None,
        primary_account_name: str = None,
        settlement_account_code: str = None,
        settlement_account_name: str = None,
        deductible_tax: bool = True,
    ) -> list:
        """根据进销项方向生成借贷平衡的凭证明细。"""
        payload = InvoiceService._normalize_payload(invoice)
        analysis = InvoiceService.analyze_payload(payload)
        blocking_issues = [item["message"] for item in analysis["issues"] if item["severity"] == "high"]
        if blocking_issues:
            raise ValueError("；".join(blocking_issues))

        invoice_type = payload["invoice_type"]
        net_amount = float(InvoiceService._money(payload["total_amount"]))
        tax_amount = float(InvoiceService._money(payload["tax_amount"]))
        gross_amount = float(InvoiceService._money(payload["total_with_tax"]))
        invoice_no = payload["invoice_no"]
        summary = f"发票 {invoice_no}"

        if invoice_type == "input":
            primary_account_code = primary_account_code or "6602"
            primary_account_name = primary_account_name or "管理费用"
            settlement_account_code = settlement_account_code or "2202"
            settlement_account_name = settlement_account_name or "应付账款"
            primary_debit = net_amount if deductible_tax else gross_amount
            entries = [{
                "account_code": primary_account_code,
                "account_name": primary_account_name,
                "debit": primary_debit,
                "credit": 0,
                "summary": summary,
            }]
            if tax_amount and deductible_tax:
                calc_rate = round(tax_amount / net_amount, 4) if net_amount > 0 else 0
                entries.append({
                    "account_code": "222101",
                    "account_name": "应交税费-应交增值税(进项税额)",
                    "debit": tax_amount,
                    "credit": 0,
                    "summary": summary,
                    "tax_type": "input",
                    "tax_amount": tax_amount,
                    "tax_rate": calc_rate,
                })
            entries.append({
                "account_code": settlement_account_code,
                "account_name": settlement_account_name,
                "debit": 0,
                "credit": gross_amount,
                "summary": summary,
            })
            return entries

        primary_account_code = primary_account_code or "6001"
        primary_account_name = primary_account_name or "主营业务收入"
        settlement_account_code = settlement_account_code or "1122"
        settlement_account_name = settlement_account_name or "应收账款"
        entries = [{
            "account_code": settlement_account_code,
            "account_name": settlement_account_name,
            "debit": gross_amount,
            "credit": 0,
            "summary": summary,
        }, {
            "account_code": primary_account_code,
            "account_name": primary_account_name,
            "debit": 0,
            "credit": net_amount,
            "summary": summary,
        }]
        if tax_amount:
            calc_rate = round(tax_amount / net_amount, 4) if net_amount > 0 else 0
            entries.append({
                "account_code": "222102",
                "account_name": "应交税费-应交增值税(销项税额)",
                "debit": 0,
                "credit": tax_amount,
                "summary": summary,
                "tax_type": "output",
                "tax_amount": tax_amount,
                "tax_rate": calc_rate,
            })
        return entries

    @staticmethod
    def generate_voucher(
        ledger_id: int,
        invoice_id: int,
        primary_account_code: str = None,
        primary_account_name: str = None,
        settlement_account_code: str = None,
        settlement_account_name: str = None,
        deductible_tax: bool = True,
    ) -> dict:
        """依据发票金额与税额自动生成对应进项/销项记账凭证并建立关联。"""
        invoice = InvoiceService.get(ledger_id, invoice_id)
        if not invoice:
            raise FileNotFoundError(f"发票 {invoice_id} 不存在")

        linked_vouchers = run_async(_invoice_repo.get_vouchers(ledger_id, invoice_id))
        if linked_vouchers:
            voucher_numbers = "、".join(item["voucher_no"] for item in linked_vouchers)
            raise ValueError(f"该发票已关联凭证 {voucher_numbers}")

        analysis = InvoiceService.analyze(ledger_id, invoice_id)
        blocking_issues = [item["message"] for item in analysis["issues"] if item["severity"] == "high"]
        if blocking_issues:
            raise ValueError("；".join(blocking_issues))

        entries = InvoiceService.build_voucher_entries(
            invoice,
            primary_account_code=primary_account_code,
            primary_account_name=primary_account_name,
            settlement_account_code=settlement_account_code,
            settlement_account_name=settlement_account_name,
            deductible_tax=deductible_tax,
        )
        invoice_type_label = "进项" if invoice.get("invoice_type") == "input" else "销项"
        counterparty = invoice.get("seller_name") if invoice.get("invoice_type") == "input" else invoice.get("buyer_name")
        description = f"{invoice_type_label}发票 {invoice.get('invoice_no')}"
        if counterparty:
            description += f" - {counterparty}"

        voucher = run_async_write(
            _invoice_repo.create_voucher_and_link(
                ledger_id=ledger_id,
                invoice_id=invoice_id,
                voucher_date=invoice.get("invoice_date") or date.today().isoformat(),
                description=description,
                entries=entries,
            ),
            ledger_id=ledger_id,
        )
        voucher_no = voucher.voucher_no

        return {
            "invoice_id": invoice_id,
            "voucher_no": voucher_no,
            "status": "draft",
            "entries": entries,
            "analysis": analysis,
        }
