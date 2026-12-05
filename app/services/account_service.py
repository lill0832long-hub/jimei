"""科目服务层 — 使用 Repository 模式"""
from app.services._utils import run_async, to_dict
from app.services._cache import (
    begin_cache_read,
    get_global_cached,
    get_ledger_cached,
    run_async_write,
    set_global_cached,
    set_ledger_cached,
)
import logging
from app.repository import (
    account_repository as _account_repo_mod,
    ledger_repository as _ledger_repo_mod,
)
from app.repository.account_repository import AccountRepository, BankAccountRepository, AuxiliaryRepository
from app.repository.ledger_repository import LedgerRepository
from app.repository.classification_repository import ClassificationRepository

logger = logging.getLogger(__name__)

_account_repo = AccountRepository()
_bank_repo = BankAccountRepository()
_aux_repo = AuxiliaryRepository()
_ledger_repo = LedgerRepository()
_classification_repo = ClassificationRepository()
_ACCOUNT_MODS = (_account_repo_mod,)
_LEDGER_MODS = (_ledger_repo_mod,)


class AccountService:
    """科目与银行账号管理"""

    # ── 科目 ──
    @staticmethod
    def get_all(ledger_id=None, active_only=True):
        """获取会计科目全量列表（只读 Core 投影 + 全局科目表缓存）。"""
        key = (bool(active_only),)
        hit, val = get_global_cached("accounts_all", key, repo_modules=_ACCOUNT_MODS)
        if hit:
            return val
        read_token = begin_cache_read()
        res = run_async(_account_repo.get_all_dicts(active_only=active_only))
        set_global_cached("accounts_all", key, res, repo_modules=_ACCOUNT_MODS, read_token=read_token)
        return res

    @staticmethod
    def add(ledger_id, code, name, category, **kwargs):
        """创建科目 — 验证编码唯一性并在落库后全局失效科目与报表缓存。"""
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
        return to_dict(run_async_write(
            _account_repo.create(code=code, name=name, category=category, **kwargs),
            ledger_id=None,
            invalidate_global=True,
        ))

    @staticmethod
    def update_account(account_id, **kwargs):
        """更新科目 — 验证父科目存在并在落库后全局失效科目与报表缓存。"""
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
        return to_dict(run_async_write(
            _account_repo.update(account_id, **kwargs),
            ledger_id=None,
            invalidate_global=True,
        ))

    @staticmethod
    def delete_account(account_id):
        """删除科目 — 检查是否有关联凭证并在删除后全局失效科目与报表缓存。"""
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
        return to_dict(run_async_write(
            _account_repo.delete(account_id),
            ledger_id=None,
            invalidate_global=True,
        ))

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
        """按指定会计准则模板批量导入科目体系并全局失效科目与报表缓存。"""
        return run_async_write(
            _account_repo.import_from_template(ledger_id, template_name),
            ledger_id=None,
            invalidate_global=True,
        )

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
        """明细账 — 按账套隔离缓存并使用范围索引查询。"""
        key = (str(account_code), year, month)
        hit, val = get_ledger_cached(ledger_id, "account_ledger", key, repo_modules=_LEDGER_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_ledger_repo.get_account_ledger(ledger_id, account_code, year, month))
        set_ledger_cached(ledger_id, "account_ledger", key, res, repo_modules=_LEDGER_MODS, read_token=read_token)
        return res

    @staticmethod
    def get_general_ledger(ledger_id, account_code=None, year=None, month=None):
        """总账 — 按账套隔离缓存并使用范围索引查询。"""
        key = (account_code, year, month)
        hit, val = get_ledger_cached(ledger_id, "general_ledger", key, repo_modules=_LEDGER_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_ledger_repo.get_general_ledger(ledger_id, account_code=account_code, year=year, month=month))
        set_ledger_cached(ledger_id, "general_ledger", key, res, repo_modules=_LEDGER_MODS, read_token=read_token)
        return res

    # ── 银行账号 ──
    @staticmethod
    def create_bank_account(ledger_id, **kwargs):
        """在指定账套下新增银行资金账户及期初余额并失效该账套缓存。"""
        return to_dict(run_async_write(
            _bank_repo.create(ledger_id=ledger_id, **kwargs),
            ledger_id=ledger_id,
        ))

    @staticmethod
    def get_bank_accounts(ledger_id):
        """查询指定账套下维护的全部银行账户列表（按账套隔离缓存）。"""
        hit, val = get_ledger_cached(ledger_id, "bank_accounts", (), repo_modules=_ACCOUNT_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = to_dict(run_async(_bank_repo.get_by_ledger(ledger_id)))
        set_ledger_cached(ledger_id, "bank_accounts", (), res, repo_modules=_ACCOUNT_MODS, read_token=read_token)
        return res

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
        """更新指定银行账户的开户行、账号或余额信息并失效缓存。"""
        return to_dict(run_async_write(_bank_repo.update(account_id, **kwargs), ledger_id=None))

    @staticmethod
    def delete_bank_account(account_id):
        """删除指定的银行账户记录并失效缓存。"""
        return to_dict(run_async_write(_bank_repo.delete(account_id), ledger_id=None))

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
        """导入已解析的银行流水，先校验账户属于当前账套并失效该账套缓存。"""
        accounts = AccountService.get_bank_accounts(ledger_id)
        if not any(account.get("id") == account_id for account in accounts):
            raise ValueError("银行账户不属于当前账套")
        return run_async_write(_bank_repo.import_statements(account_id, rows), ledger_id=ledger_id)

    @staticmethod
    def auto_match(ledger_id, account_id):
        """按金额与日期规则自动匹配银行流水与系统记账凭证并失效该账套缓存。"""
        return run_async_write(_bank_repo.auto_match(account_id), ledger_id=ledger_id)

    @staticmethod
    def match_statement(ledger_id, statement_id, voucher_no=None):
        """手动将单条银行流水与指定记账凭证标记为已勾稽并失效该账套缓存。"""
        return to_dict(run_async_write(
            _bank_repo.match_statement(statement_id, voucher_no=voucher_no),
            ledger_id=ledger_id,
        ))

    @staticmethod
    def unmatch_statement(ledger_id, statement_id):
        """取消单条银行流水的已对账勾稽状态并失效该账套缓存。"""
        return to_dict(run_async_write(_bank_repo.unmatch_statement(statement_id), ledger_id=ledger_id))

    @staticmethod
    def parse_bank_csv(file_content):
        """银行CSV解析 — 使用 Repository 模式"""
        return ClassificationRepository.parse_bank_csv(file_content)

    # ── 辅助核算 ──
    @staticmethod
    def create_auxiliary(ledger_id, name, category=None, code=None, aux_type=None):
        """在指定账套下新增辅助核算档案（客户/供应商/部门/员工/项目）并失效该账套缓存。"""
        real_type = aux_type or category
        if not name or not str(name).strip():
            raise ValueError("辅助核算名称不能为空")
        if not real_type or not str(real_type).strip():
            raise ValueError("辅助核算类型不能为空")
        real_code = (str(code).strip() if code else str(name).strip())
        return to_dict(run_async_write(
            _aux_repo.create(
                ledger_id=ledger_id, aux_type=str(real_type).strip(),
                code=real_code, name=str(name).strip(),
            ),
            ledger_id=ledger_id,
        ))

    @staticmethod
    def get_auxiliaries(ledger_id, category=None):
        """按账套及可选分类查询辅助核算档案列表（按账套隔离缓存）。"""
        key = (category,)
        hit, val = get_ledger_cached(ledger_id, "auxiliaries", key, repo_modules=_ACCOUNT_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = to_dict(run_async(_aux_repo.get_by_ledger(ledger_id, aux_type=category)))
        set_ledger_cached(ledger_id, "auxiliaries", key, res, repo_modules=_ACCOUNT_MODS, read_token=read_token)
        return res

    @staticmethod
    def update_auxiliary(aux_id, **kwargs):
        """更新指定辅助核算档案的名称、编码或分类属性并失效缓存。"""
        return to_dict(run_async_write(_aux_repo.update(aux_id, **kwargs), ledger_id=None))

    @staticmethod
    def delete_auxiliary(aux_id):
        """删除指定的辅助核算档案记录并失效缓存。"""
        return to_dict(run_async_write(_aux_repo.delete(aux_id), ledger_id=None))

    @staticmethod
    def save_aux_mapping(ledger_id, aux_type, aux_id, voucher_no, entry_id=None, aux_name=None):
        """辅助核算映射 — 写入后精准失效该账套缓存。"""
        return run_async_write(
            _aux_repo.save_aux_mapping(
                entry_id=entry_id, aux_type=aux_type, aux_id=aux_id, aux_name=aux_name
            ),
            ledger_id=ledger_id,
        )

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

    # ── 期初余额 Excel 批量导入与自动借贷试算 ──

    @staticmethod
    def _natural_direction(category: str) -> str:
        """按会计科目大类返回标准余额方向（资产/费用/成本为借，负债/权益/收入为贷）。"""
        return "借" if str(category or "").strip() in ("资产", "费用", "成本") else "贷"

    @staticmethod
    def _excel_safe_text(val) -> str:
        """清洗写入 Excel 单元格的文本并阻断公式注入（=, +, -, @ 开头自动加单引号转义）。"""
        txt = str(val or "")
        if txt and txt[0] in ("=", "+", "-", "@", "\t", "\r"):
            return "'" + txt
        return txt

    @staticmethod
    def generate_opening_balance_template_bytes(ledger_id: int) -> bytes:
        """预填充当前账套全量启用科目表生成 `.xlsx` 期初余额导入模板并返回纯内存字节流。"""
        import io
        import openpyxl
        from openpyxl.styles import Alignment, Font, PatternFill

        lid = int(ledger_id)
        accounts = sorted(
            AccountService.get_all(lid, active_only=True) or [],
            key=lambda a: str(a.get("code") or ""),
        )
        wb = openpyxl.Workbook()
        try:
            ws = wb.active
            ws.title = "期初余额导入模板"
            headers = ["科目编码", "科目名称", "科目类别", "余额方向", "期初余额(元)"]
            ws.append(headers)

            header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
            header_font = Font(color="FFFFFF", bold=True, size=11)
            for col_idx in range(1, len(headers) + 1):
                cell = ws.cell(row=1, column=col_idx)
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal="center", vertical="center")
            ws.row_dimensions[1].height = 24
            ws.freeze_panes = "A2"

            for acc in accounts:
                code = str(acc.get("code") or "").strip()
                name = str(acc.get("name") or "").strip()
                cat = str(acc.get("category") or "").strip()
                direction = AccountService._natural_direction(cat)
                ws.append([
                    AccountService._excel_safe_text(code),
                    AccountService._excel_safe_text(name),
                    AccountService._excel_safe_text(cat),
                    direction,
                    None,
                ])
                row_num = ws.max_row
                ws.cell(row=row_num, column=1).number_format = "@"
                ws.cell(row=row_num, column=4).alignment = Alignment(horizontal="center")
                ws.cell(row=row_num, column=5).number_format = "#,##0.00"

            widths = {"A": 14, "B": 28, "C": 12, "D": 12, "E": 18}
            for col_letter, width in widths.items():
                ws.column_dimensions[col_letter].width = width

            guide = wb.create_sheet(title="填写说明")
            guide.append(["期初余额批量导入填写说明"])
            guide.append(["1. 请在「期初余额导入模板」工作表的 E 列（期初余额(元)）填写各科目期初余额，未涉及的科目留空或填 0 即可自动忽略。"])
            guide.append(["2. 资产/费用/成本类科目默认余额方向为「借」，负债/权益/收入类默认余额方向为「贷」。"])
            guide.append(["3. 备抵科目（如 1602 累计折旧、1702 累计摊销）可将余额方向改为「贷」填正数，或保持「借」填负数，系统自动折算试算借贷平衡。"])
            guide.append(["4. 上传后系统将自动执行借贷平衡试算，借方合计须等于贷方合计方可正式写入期初余额。"])
            guide.column_dimensions["A"].width = 92

            buf = io.BytesIO()
            wb.save(buf)
            return buf.getvalue()
        finally:
            try:
                wb.close()
            except Exception:
                pass

    @staticmethod
    def _parse_opening_raw_rows(raw_bytes: bytes, filename: str) -> list[tuple[int, list]]:
        """将上传的 `.xlsx` 或 `.csv` 原始字节解析为 `(行号, 列值列表)` 序列。"""
        import csv
        import io
        from app.services.storage_service import MAX_FILE_BYTES

        if not raw_bytes:
            raise ValueError("上传文件内容为空")
        if len(raw_bytes) > MAX_FILE_BYTES:
            raise ValueError(f"上传文件超出 {MAX_FILE_BYTES // (1024 * 1024)}MB 大小上限")

        fname = str(filename or "").strip().lower()
        is_csv = fname.endswith(".csv")
        if not is_csv and not fname.endswith(".xlsx"):
            # 允许魔数判断：ZIP 头 PK\x03\x04 视为 xlsx，否则按 CSV 尝试
            if raw_bytes[:4] != b"PK\x03\x04":
                is_csv = True

        if is_csv:
            text_data = None
            for enc in ("utf-8-sig", "utf-8", "gb18030"):
                try:
                    text_data = raw_bytes.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if text_data is None:
                raise ValueError("CSV 文件编码无法识别，请另存为 UTF-8 或 Excel (.xlsx) 格式")
            reader = csv.reader(io.StringIO(text_data))
            return [(idx, list(row)) for idx, row in enumerate(reader, start=1)]

        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True)
        try:
            ws = wb.active
            return [(idx, list(row)) for idx, row in enumerate(ws.iter_rows(values_only=True), start=1)]
        finally:
            try:
                wb.close()
            except Exception:
                pass

    @staticmethod
    def preview_opening_balances_excel(
        ledger_id: int,
        raw_bytes: bytes,
        filename: str = "opening_balances.xlsx",
    ) -> dict:
        """解析 `.xlsx`/`.csv` 期初余额表，逐行校验科目编码并精确汇总借贷试算平衡预览结果。"""
        import math

        lid = int(ledger_id)
        all_rows = AccountService._parse_opening_raw_rows(raw_bytes, filename)
        if not all_rows:
            raise ValueError("文件内未检测到任何数据行")

        # 定位表头行并识别列映射（支持中英文列名与标准 5 列模板）
        header_row_idx = 0
        col_code, col_dir, col_bal = 0, 3, 4
        for pos, (_, cells) in enumerate(all_rows[:5]):
            norm_cells = [str(c or "").strip().lower() for c in cells]
            if any(h in ("科目编码", "科目代码", "account_code", "code") for h in norm_cells):
                header_row_idx = pos
                for ci, h in enumerate(norm_cells):
                    if h in ("科目编码", "科目代码", "account_code", "code"):
                        col_code = ci
                    elif h in ("余额方向", "方向", "direction", "借贷方向"):
                        col_dir = ci
                    elif any(k in h for k in ("期初余额", "期初", "余额", "balance", "amount")):
                        if h not in ("余额方向",):
                            col_bal = ci
                break
        else:
            # 无表头匹配时默认第一行为表头，3 列文件自动将第 3 列视为余额列
            first_len = len(all_rows[0][1])
            if first_len == 3:
                col_code, col_dir, col_bal = 0, -1, 2
            elif first_len == 2:
                col_code, col_dir, col_bal = 0, -1, 1

        acct_map = {
            str(a.get("code") or "").strip(): a
            for a in (AccountService.get_all(lid, active_only=True) or [])
            if str(a.get("code") or "").strip()
        }

        valid_rows: list[dict] = []
        errors: list[str] = []
        seen_codes: set[str] = set()
        total_dr_cents = 0
        total_cr_cents = 0
        scanned_rows = 0

        for row_no, cells in all_rows[header_row_idx + 1:]:
            if not cells or all(c is None or str(c).strip() == "" for c in cells):
                continue
            scanned_rows += 1

            raw_code = cells[col_code] if col_code < len(cells) else None
            raw_dir = cells[col_dir] if (0 <= col_dir < len(cells)) else None
            raw_bal = cells[col_bal] if col_bal < len(cells) else None

            code = str(raw_code or "").strip().lstrip("'")
            if code.endswith(".0") and code[:-2].isdigit():
                code = code[:-2]

            bal_str = str(raw_bal if raw_bal is not None else "").strip()
            if bal_str == "":
                continue
            bal_clean = bal_str.replace(",", "").replace("¥", "").replace("￥", "").replace(" ", "")
            try:
                bal_val = float(bal_clean)
            except (TypeError, ValueError):
                errors.append(f"第 {row_no} 行（科目 {code or '空'}）：期初余额 '{bal_str}' 不是有效数字")
                continue
            if not math.isfinite(bal_val) or abs(bal_val) > 1e12:
                errors.append(f"第 {row_no} 行（科目 {code or '空'}）：期初余额超出允许范围")
                continue

            val_cents = int(round(bal_val * 100))
            if val_cents == 0:
                continue

            if not code:
                errors.append(f"第 {row_no} 行：缺少科目编码")
                continue
            acct = acct_map.get(code)
            if acct is None:
                errors.append(f"第 {row_no} 行：科目编码 '{code}' 不存在于当前账套科目表")
                continue
            if code in seen_codes:
                errors.append(f"第 {row_no} 行：科目编码 '{code}' 重复填写")
                continue
            seen_codes.add(code)

            natural_dir = AccountService._natural_direction(acct.get("category", ""))
            dir_raw_s = str(raw_dir or "").strip().lower()
            if dir_raw_s in ("",):
                chosen_dir = natural_dir
            elif dir_raw_s in ("借", "借方", "debit", "dr"):
                chosen_dir = "借"
            elif dir_raw_s in ("贷", "贷方", "credit", "cr"):
                chosen_dir = "贷"
            else:
                errors.append(f"第 {row_no} 行（科目 {code}）：余额方向 '{raw_dir}' 无效，仅支持「借」或「贷」")
                continue

            # 按报表引擎口径折算带方向存储余额（与自然方向一致为同号，相反取负）
            stored_cents = val_cents if chosen_dir == natural_dir else -val_cents
            if natural_dir == "借":
                dr_cents = stored_cents if stored_cents >= 0 else 0
                cr_cents = -stored_cents if stored_cents < 0 else 0
            else:
                cr_cents = stored_cents if stored_cents >= 0 else 0
                dr_cents = -stored_cents if stored_cents < 0 else 0

            total_dr_cents += dr_cents
            total_cr_cents += cr_cents
            valid_rows.append({
                "row_no": row_no,
                "account_code": code,
                "account_name": str(acct.get("name") or ""),
                "category": str(acct.get("category") or ""),
                "direction": "借" if dr_cents > 0 else "贷",
                "balance": round(stored_cents / 100.0, 2),
                "debit": round(dr_cents / 100.0, 2),
                "credit": round(cr_cents / 100.0, 2),
            })

        diff_cents = total_dr_cents - total_cr_cents
        balanced = bool(len(valid_rows) > 0 and len(errors) == 0 and diff_cents == 0)
        return {
            "filename": str(filename or ""),
            "total_rows": scanned_rows,
            "valid_count": len(valid_rows),
            "error_count": len(errors),
            "total_debit": round(total_dr_cents / 100.0, 2),
            "total_credit": round(total_cr_cents / 100.0, 2),
            "diff": round(diff_cents / 100.0, 2),
            "balanced": balanced,
            "valid_rows": valid_rows,
            "errors": errors,
        }

    @staticmethod
    def batch_import_opening_balances(
        ledger_id: int,
        year: int,
        month: int,
        rows: list[dict],
        *,
        actor=None,
        allow_unbalanced: bool = False,
    ) -> dict:
        """原子批量写入期初余额：强制权限/到期只读校验与借贷平衡试算（不平默认拦截），单一 `get_write_db()` 事务落盘并写审计日志。"""
        import math
        from sqlalchemy import and_, select
        from app.models.base import get_write_db
        from app.models.opening_balance import OpeningBalance

        lid = int(ledger_id)
        y = int(year)
        m = int(month)
        if y < 2000 or y > 2100 or m < 1 or m > 12:
            raise ValueError(f"无效的会计期间：{year}-{month}")

        if actor is not None:
            from app.services.auth_service import AuthService
            from app.services.entitlement_service import EntitlementService

            if not AuthService.can_access_ledger(actor, lid):
                raise PermissionError("无权操作未授权的企业账套期初余额")
            EntitlementService.assert_write_allowed(actor, ledger_id=lid, action_label="批量导入期初余额")
            if not AuthService.check_permission(actor, "manage_accounts", ledger_id=lid):
                raise PermissionError("当前角色无权批量导入期初余额，仅管理员、企业主或财务主管可执行此操作")

        if not rows or not isinstance(rows, list):
            raise ValueError("期初余额导入列表不能为空，请先上传并核对至少一条有效科目数据")

        acct_map = {
            str(a.get("code") or "").strip(): a
            for a in (AccountService.get_all(lid, active_only=True) or [])
            if str(a.get("code") or "").strip()
        }

        clean_items: list[tuple[str, float]] = []
        seen: set[str] = set()
        total_dr_cents = 0
        total_cr_cents = 0

        for idx, item in enumerate(rows, start=1):
            if not isinstance(item, dict):
                raise ValueError(f"第 {idx} 条期初数据格式无效")
            code = str(item.get("account_code") or item.get("code") or "").strip()
            if not code or code not in acct_map:
                raise ValueError(f"第 {idx} 条科目编码 '{code}' 不存在于当前账套科目表")
            if code in seen:
                raise ValueError(f"科目编码 '{code}' 在本次批量导入中重复出现")
            seen.add(code)

            try:
                bal_val = float(item.get("balance", 0))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"科目 '{code}' 期初余额格式无效") from exc
            if not math.isfinite(bal_val) or abs(bal_val) > 1e12:
                raise ValueError(f"科目 '{code}' 期初余额超出允许范围")

            stored_cents = int(round(bal_val * 100))
            natural_dir = AccountService._natural_direction(acct_map[code].get("category", ""))
            if natural_dir == "借":
                dr_cents = stored_cents if stored_cents >= 0 else 0
                cr_cents = -stored_cents if stored_cents < 0 else 0
            else:
                cr_cents = stored_cents if stored_cents >= 0 else 0
                dr_cents = -stored_cents if stored_cents < 0 else 0

            total_dr_cents += dr_cents
            total_cr_cents += cr_cents
            clean_items.append((code, round(stored_cents / 100.0, 2)))

        diff_cents = total_dr_cents - total_cr_cents
        if not allow_unbalanced and diff_cents != 0:
            raise ValueError(
                f"期初余额借贷不平衡：借方合计 ¥{total_dr_cents / 100.0:,.2f}，"
                f"贷方合计 ¥{total_cr_cents / 100.0:,.2f}，"
                f"差额 ¥{abs(diff_cents) / 100.0:,.2f}，请核对平账后再导入"
            )

        async def _commit_batch():
            """在单一写事务内原子批量 Upsert 当前期间全部期初余额记录。"""
            async with get_write_db() as session:
                codes = [c for c, _ in clean_items]
                existing_rows = (
                    await session.execute(
                        select(OpeningBalance).where(
                            and_(
                                OpeningBalance.ledger_id == lid,
                                OpeningBalance.year == y,
                                OpeningBalance.month == m,
                                OpeningBalance.account_code.in_(codes),
                            )
                        )
                    )
                ).scalars().all()
                existing_map = {str(r.account_code): r for r in existing_rows}
                for code, bal in clean_items:
                    ob = existing_map.get(code)
                    if ob is not None:
                        ob.balance = bal
                    else:
                        session.add(
                            OpeningBalance(
                                ledger_id=lid,
                                account_code=code,
                                year=y,
                                month=m,
                                balance=bal,
                            )
                        )
                await session.flush()

        run_async_write(_commit_batch(), ledger_id=lid)

        try:
            from app.services.auth_service import AuthService
            AuthService.log_audit(
                lid,
                action="batch_import_opening_balances",
                module="settings",
                detail=(
                    f"批量导入 {y}年{m:02d}月 期初余额 {len(clean_items)} 个科目"
                    f"（借方合计 ¥{total_dr_cents / 100.0:,.2f} / 贷方合计 ¥{total_cr_cents / 100.0:,.2f}）"
                ),
                user_id=actor.get("id") if isinstance(actor, dict) else None,
                operator_name=actor.get("username") if isinstance(actor, dict) else None,
                target_table="opening_balances",
            )
        except Exception:
            pass

        return {
            "ledger_id": lid,
            "year": y,
            "month": m,
            "imported_count": len(clean_items),
            "total_debit": round(total_dr_cents / 100.0, 2),
            "total_credit": round(total_cr_cents / 100.0, 2),
            "diff": round(diff_cents / 100.0, 2),
            "balanced": diff_cents == 0,
        }