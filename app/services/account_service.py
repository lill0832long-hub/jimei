"""科目服务层 — 使用 Repository 模式"""
from app.services._utils import run_async, to_dict
import logging
from app.repository.account_repository import AccountRepository, BankAccountRepository, AuxiliaryRepository
from app.repository.ledger_repository import LedgerRepository
from app.repository.classification_repository import ClassificationRepository

logger = logging.getLogger(__name__)

_account_repo = AccountRepository()
_bank_repo = BankAccountRepository()
_aux_repo = AuxiliaryRepository()
_ledger_repo = LedgerRepository()
_classification_repo = ClassificationRepository()


class AccountService:
    """科目与银行账号管理"""

    # ── 科目 ──
    @staticmethod
    def get_all(ledger_id=None, active_only=True):
        """获取会计科目全量列表（默认仅返回启用状态科目）。"""
        return to_dict(run_async(_account_repo.get_all(active_only=active_only)))

    @staticmethod
    def add(ledger_id, code, name, category, **kwargs):
        """创建科目 — 验证编码唯一性"""
        if not code or not str(code).strip():
            raise ValueError("科目编码不能为空")
        if not name or not str(name).strip():
            raise ValueError("科目名称不能为空")

        # 检查编码唯一性
        existing = to_dict(run_async(_account_repo.search(str(code).strip(), limit=1)))
        if existing:
            # search 可能返回模糊匹配，精确比较编码
            matched = [a for a in existing if a.get("code") == str(code).strip()]
            if matched:
                raise ValueError(f"科目编码 '{code}' 已存在")

        logger.info(f"Creating account code={code}, name={name}, category={category}")
        return to_dict(run_async(_account_repo.create(code=code, name=name, category=category, **kwargs)))

    @staticmethod
    def update_account(account_id, **kwargs):
        """更新科目 — 验证父科目存在"""
        parent_code = kwargs.get("parent_code")
        if parent_code is not None and str(parent_code).strip():
            parent_code = str(parent_code).strip()
            # 验证父科目存在
            parent = to_dict(run_async(_account_repo.search(parent_code, limit=5)))
            if parent:
                parent_matched = [a for a in parent if a.get("code") == parent_code]
            else:
                parent_matched = []
            if not parent_matched:
                raise ValueError(f"父科目编码 '{parent_code}' 不存在")

            # 不能将自己设为自己的父科目
            account = to_dict(run_async(_account_repo.get_by_id(account_id))) if hasattr(_account_repo, "get_by_id") else None
            if account and account.get("code") == parent_code:
                raise ValueError("不能将科目自身设为父科目")

        logger.info(f"Updating account {account_id}")
        return to_dict(run_async(_account_repo.update(account_id, **kwargs)))

    @staticmethod
    def delete_account(account_id):
        """删除科目 — 检查是否有关联凭证"""
        account = to_dict(run_async(_account_repo.get_by_id(account_id))) if hasattr(_account_repo, "get_by_id") else None
        if account:
            account_code = account.get("code")
            if account_code:
                count = run_async(_account_repo.count_journal_entries(account_code))
                if count > 0:
                    raise PermissionError(
                        f"科目 '{account_code}' 已被 {count} 条凭证明细引用，无法删除"
                    )

        logger.info(f"Deleting account {account_id}")
        return to_dict(run_async(_account_repo.delete(account_id)))

    @staticmethod
    def search(keyword, limit=10):
        """按科目编码或名称关键词模糊检索会计科目。"""
        return to_dict(run_async(_account_repo.search(keyword, limit=limit)))

    @staticmethod
    def get_defaults(system_type=None):
        """获取内置标准企业/小企业会计准则默认科目列表。"""
        if system_type is not None:
            from database.account import get_default_accounts
            return get_default_accounts(system_type)
        return to_dict(run_async(_account_repo.get_defaults()))

    @staticmethod
    def import_from_template(ledger_id, template_name):
        """按指定会计准则模板批量导入科目体系。"""
        return run_async(_account_repo.import_from_template(ledger_id, template_name))

    @staticmethod
    def get_suggestions(ledger_id, account_code):
        """基于历史凭证统计返回常用配套对方科目智能推荐。"""
        return to_dict(run_async(_account_repo.get_suggestions(ledger_id, account_code)))

    @staticmethod
    def get_avg_amount(ledger_id, account_code):
        """计算指定科目在账套历史凭证中的平均发生金额。"""
        return run_async(_account_repo.get_avg_amount(ledger_id, account_code))

    @staticmethod
    def get_ledger(ledger_id, account_code, year=None, month=None):
        """明细账 — 使用 Repository 模式"""
        return run_async(_ledger_repo.get_account_ledger(ledger_id, account_code, year, month))

    @staticmethod
    def get_general_ledger(ledger_id, account_code=None, year=None, month=None):
        """总账 — 使用 Repository 模式"""
        return run_async(_ledger_repo.get_general_ledger(ledger_id, account_code=account_code, year=year, month=month))

    # ── 银行账号 ──
    @staticmethod
    def create_bank_account(ledger_id, **kwargs):
        """在指定账套下新增银行资金账户及期初余额。"""
        return to_dict(run_async(_bank_repo.create(ledger_id=ledger_id, **kwargs)))

    @staticmethod
    def get_bank_accounts(ledger_id):
        """查询指定账套下维护的全部银行账户列表。"""
        return to_dict(run_async(_bank_repo.get_by_ledger(ledger_id)))

    @staticmethod
    def get_bank_account(bank_id):
        """按主键 ID 查询单个银行账户详情。"""
        return to_dict(run_async(_bank_repo.get_by_id(int(bank_id))))

    @staticmethod
    def get_cash_report(ledger_id, start_date=None, end_date=None):
        """汇总指定账套及日期区间内的现金与银行资金收支日报。"""
        return run_async(_bank_repo.get_cash_report(
            ledger_id,
            start_date=start_date,
            end_date=end_date,
        ))

    @staticmethod
    def update_bank_account(account_id, **kwargs):
        """更新指定银行账户的开户行、账号或余额信息。"""
        return to_dict(run_async(_bank_repo.update(account_id, **kwargs)))

    @staticmethod
    def delete_bank_account(account_id):
        """删除指定的银行账户记录。"""
        return to_dict(run_async(_bank_repo.delete(account_id)))

    # ── 银行对账 ──
    @staticmethod
    def get_bank_reconciliation(ledger_id, account_id, year=None, month=None):
        """查询指定银行账户的银行存款余额调节表及未达账项。"""
        return run_async(_bank_repo.get_reconciliation(account_id, year=year, month=month))

    @staticmethod
    def get_bank_statements(ledger_id, account_id):
        """查询指定银行账户导入的全部银行流水明细。"""
        return to_dict(run_async(_bank_repo.get_statements(account_id)))

    @staticmethod
    def get_unmatched(ledger_id, account_id):
        """查询指定银行账户尚未与记账凭证勾稽的未对账流水。"""
        return to_dict(run_async(_bank_repo.get_unmatched_statements(account_id)))

    @staticmethod
    def import_bank_statement(ledger_id, account_id, rows):
        """导入已解析的银行流水，先校验账户属于当前账套。"""
        accounts = AccountService.get_bank_accounts(ledger_id)
        if not any(account.get("id") == account_id for account in accounts):
            raise ValueError("银行账户不属于当前账套")
        return run_async(_bank_repo.import_statements(account_id, rows))

    @staticmethod
    def auto_match(ledger_id, account_id):
        """按金额与日期规则自动匹配银行流水与系统记账凭证。"""
        return run_async(_bank_repo.auto_match(account_id))

    @staticmethod
    def match_statement(ledger_id, statement_id, voucher_no=None):
        """手动将单条银行流水与指定记账凭证标记为已勾稽。"""
        return to_dict(run_async(_bank_repo.match_statement(statement_id, voucher_no=voucher_no)))

    @staticmethod
    def unmatch_statement(ledger_id, statement_id):
        """取消单条银行流水的已对账勾稽状态。"""
        return to_dict(run_async(_bank_repo.unmatch_statement(statement_id)))

    @staticmethod
    def parse_bank_csv(file_content):
        """银行CSV解析 — 使用 Repository 模式"""
        return ClassificationRepository.parse_bank_csv(file_content)

    # ── 辅助核算 ──
    @staticmethod
    def create_auxiliary(ledger_id, name, category=None, code=None, aux_type=None):
        """在指定账套下新增辅助核算档案（客户/供应商/部门/员工/项目）。"""
        real_type = aux_type or category
        if not name or not str(name).strip():
            raise ValueError("辅助核算名称不能为空")
        if not real_type or not str(real_type).strip():
            raise ValueError("辅助核算类型不能为空")
        real_code = (str(code).strip() if code else str(name).strip())
        return to_dict(run_async(_aux_repo.create(
            ledger_id=ledger_id, aux_type=str(real_type).strip(),
            code=real_code, name=str(name).strip(),
        )))

    @staticmethod
    def get_auxiliaries(ledger_id, category=None):
        """按账套及可选分类查询辅助核算档案列表。"""
        return to_dict(run_async(_aux_repo.get_by_ledger(ledger_id, aux_type=category)))

    @staticmethod
    def update_auxiliary(aux_id, **kwargs):
        """更新指定辅助核算档案的名称、编码或分类属性。"""
        return to_dict(run_async(_aux_repo.update(aux_id, **kwargs)))

    @staticmethod
    def delete_auxiliary(aux_id):
        """删除指定的辅助核算档案记录。"""
        return to_dict(run_async(_aux_repo.delete(aux_id)))

    @staticmethod
    def save_aux_mapping(ledger_id, aux_type, aux_id, voucher_no, entry_id=None, aux_name=None):
        """辅助核算映射 — 使用 Repository 模式"""
        return run_async(_aux_repo.save_aux_mapping(
            entry_id=entry_id, aux_type=aux_type, aux_id=aux_id, aux_name=aux_name))

    @staticmethod
    def get_aux_mapping(ledger_id, voucher_no, entry_id=None):
        """辅助核算映射查询 — 使用 Repository 模式"""
        return run_async(_aux_repo.get_aux_mapping(entry_id=entry_id))

    @staticmethod
    def get_aux_balance(ledger_id, aux_type, aux_id, year, month):
        """辅助核算余额 — 使用 Repository 模式"""
        return run_async(_aux_repo.get_aux_balance(ledger_id, aux_type, year=year, month=month))

    @staticmethod
    def multi_aux_search(ledger_id, **kwargs):
        """多维度辅助核算查询 — 使用 Repository 模式"""
        return run_async(_aux_repo.multi_aux_search(
            ledger_id, kwargs.get("aux_filters"), year=kwargs.get("year"), month=kwargs.get("month")
        ))