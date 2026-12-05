"""A4 规范中国会计凭证双联套打与 A4 三栏式账簿装订打印引擎。

全程嵌入后端私有开源可商用中文字体 `app/assets/fonts/LXGWNeoXiHeiPlus.ttf`
（IPA Font License v1.0，物理隔离于前端静态目录之外，零商业字体），
默认输出至 `%TEMP%/nivo_exports`，绝不污染项目源码仓库。
"""
import os
import tempfile
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Optional

from app.services.account_service import AccountService
from app.services.ledger_service import LedgerService
from app.services.report_service import ReportService
from app.services.voucher_service import VoucherService
from app.utils.pdf import resolve_commercial_safe_cjk_font

_CN_DIGITS = "零壹贰叁肆伍陆柒捌玖"
_CN_INT_UNITS = ("", "拾", "佰", "仟")
_CN_SEC_UNITS = ("", "万", "亿", "兆")


def amount_to_rmb_upper(amount) -> str:
    """将数值金额转换为符合中国财务规范的人民币大写字符串（壹贰叁肆伍陆柒捌玖拾佰仟万亿圆角分整）。"""
    try:
        dec = Decimal(str(0 if amount is None else amount)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    except (InvalidOperation, ValueError):
        return "零圆整"

    negative = dec < 0
    dec = abs(dec)
    total_fen = int(dec * 100)
    if total_fen == 0:
        return "零圆整"

    yuan = total_fen // 100
    jiao = (total_fen // 10) % 10
    fen = total_fen % 10

    def _section_to_cn(sec: int) -> str:
        """将 0–9999 的四位整数段转换为标准中文大写。"""
        out = ""
        zero_flag = False
        for i in range(4):
            d = sec % 10
            sec //= 10
            if d == 0:
                if out and not zero_flag:
                    zero_flag = True
            else:
                if zero_flag:
                    out = "零" + out
                    zero_flag = False
                out = _CN_DIGITS[d] + _CN_INT_UNITS[i] + out
        return out

    int_part = ""
    if yuan > 0:
        sec_idx = 0
        need_zero = False
        tmp = yuan
        while tmp > 0:
            sec = tmp % 10000
            tmp //= 10000
            if sec > 0:
                sec_str = _section_to_cn(sec) + _CN_SEC_UNITS[sec_idx]
                if need_zero and int_part:
                    int_part = sec_str + "零" + int_part
                else:
                    int_part = sec_str + int_part
                need_zero = sec < 1000
            else:
                if int_part:
                    need_zero = True
            sec_idx += 1
        int_part += "圆"

    dec_part = ""
    if jiao == 0 and fen == 0:
        dec_part = "整"
    elif jiao > 0 and fen == 0:
        dec_part = f"{_CN_DIGITS[jiao]}角整"
    elif jiao == 0 and fen > 0:
        dec_part = (f"零{_CN_DIGITS[fen]}分" if yuan > 0 else f"{_CN_DIGITS[fen]}分")
    else:
        dec_part = f"{_CN_DIGITS[jiao]}角{_CN_DIGITS[fen]}分"

    prefix = "负" if negative else ""
    return f"{prefix}{int_part}{dec_part}"


def _resolve_temp_pdf_path(default_filename: str, filepath: Optional[str] = None) -> str:
    """解析打印输出 PDF 路径（未指定时默认落盘 `%TEMP%/nivo_exports` 防污染仓库）。"""
    if filepath:
        parent = os.path.dirname(os.path.abspath(filepath))
        if parent:
            os.makedirs(parent, exist_ok=True)
        return os.path.abspath(filepath)
    out_dir = os.path.join(tempfile.gettempdir(), "nivo_exports")
    os.makedirs(out_dir, exist_ok=True)
    return os.path.join(out_dir, default_filename)


def _split_subject(account_code: str, account_name: str) -> tuple[str, str]:
    """将科目名称拆分为「总账科目」与「明细科目」两栏用于标准中国会计记账凭证套打。"""
    name = str(account_name or "").strip()
    code = str(account_code or "").strip()
    if "-" in name:
        head, tail = name.split("-", 1)
        return f"{code[:4]} {head.strip()}".strip(), tail.strip()
    if "/" in name:
        head, tail = name.split("/", 1)
        return f"{code[:4]} {head.strip()}".strip(), tail.strip()
    return (f"{code} {name}".strip() if code else name), "—"


def _truncate_text(text: str, max_chars: int) -> str:
    """按字符上限安全截断单元格文本防止超出表格边框。"""
    s = str(text or "").strip().replace("\r", " ").replace("\n", " ")
    if len(s) <= max_chars:
        return s
    return s[: max(1, max_chars - 1)] + "…"


def _draw_binding_margin(c, font_name: str, page_h: float, mm_unit: float) -> None:
    """在 A4 纸张左侧 18mm 绘制规范财务装订线、竖排「装订线」字样与双装订孔圆圈。"""
    from reportlab.lib import colors

    bind_x = 18 * mm_unit
    c.saveState()
    c.setStrokeColor(colors.HexColor("#9CA3AF"))
    c.setLineWidth(0.6)
    c.setDash(3, 2)
    c.line(bind_x, 12 * mm_unit, bind_x, page_h - 12 * mm_unit)
    c.setDash()

    # 两个标准 80mm 间距财务装订孔圆圈
    mid_y = page_h / 2.0
    c.setStrokeColor(colors.HexColor("#6B7280"))
    c.setLineWidth(0.7)
    for hy in (mid_y + 40 * mm_unit, mid_y - 40 * mm_unit):
        c.circle(9 * mm_unit, hy, 2.6 * mm_unit, stroke=1, fill=0)

    # 左侧竖排「装 订 线」字样
    c.setFillColor(colors.HexColor("#6B7280"))
    c.setFont(font_name, 8)
    for char, offset in (("装", 14), ("订", 0), ("线", -14)):
        c.drawCentredString(9 * mm_unit, mid_y + offset * mm_unit, char)
    c.restoreState()


def _draw_cut_line(c, font_name: str, page_w: float, mid_y: float, mm_unit: float) -> None:
    """在 A4 双联凭证页中部绘制横向裁切虚线及「沿此虚线裁切」提示（纯字库安全字符，零缺字框）。"""
    from reportlab.lib import colors

    c.saveState()
    c.setStrokeColor(colors.HexColor("#9CA3AF"))
    c.setLineWidth(0.6)
    c.setDash(4, 3)
    c.line(18 * mm_unit, mid_y, page_w - 8 * mm_unit, mid_y)
    c.setDash()
    c.setFillColor(colors.white)
    c.rect(page_w / 2.0 - 24 * mm_unit, mid_y - 2.5 * mm_unit, 48 * mm_unit, 5 * mm_unit, stroke=0, fill=1)
    c.setFillColor(colors.HexColor("#6B7280"))
    c.setFont(font_name, 7.5)
    c.drawCentredString(page_w / 2.0, mid_y - 1.0 * mm_unit, "- - 沿此虚线裁切 - -")
    c.restoreState()


def _draw_single_voucher_half(
    c,
    font_name: str,
    voucher: dict,
    entries_slice: list[dict],
    company: str,
    ledger_name: str,
    page_idx: int,
    page_total: int,
    top_y: float,
    mm_unit: float,
) -> None:
    """在 A4 半页区域内精准绘制单张标准中国会计记账凭证。"""
    from reportlab.lib import colors

    left_x = 23 * mm_unit
    box_w = 179 * mm_unit
    right_x = left_x + box_w

    c.saveState()

    # 1) 居中标题「记  账  凭  证」+ 双下划线
    c.setFillColor(colors.HexColor("#111827"))
    c.setFont(font_name, 14)
    title_y = top_y - 7 * mm_unit
    c.drawCentredString(left_x + box_w / 2.0, title_y, "记  账  凭  证")
    c.setStrokeColor(colors.HexColor("#111827"))
    c.setLineWidth(1.0)
    c.line(left_x + box_w / 2.0 - 22 * mm_unit, title_y - 2.2 * mm_unit, left_x + box_w / 2.0 + 22 * mm_unit, title_y - 2.2 * mm_unit)
    c.setLineWidth(0.4)
    c.line(left_x + box_w / 2.0 - 22 * mm_unit, title_y - 3.3 * mm_unit, left_x + box_w / 2.0 + 22 * mm_unit, title_y - 3.3 * mm_unit)

    # 2) 表头元信息行
    meta_y = top_y - 16 * mm_unit
    c.setFont(font_name, 8)
    unit_label = company or ledger_name or "默认核算单位"
    c.drawString(left_x, meta_y, f"核算单位：{_truncate_text(unit_label, 22)}")
    c.drawCentredString(left_x + box_w / 2.0, meta_y, f"日期：{voucher.get('date') or ''}")
    page_suffix = f"（{page_idx}/{page_total}）" if page_total > 1 else ""
    att_count = int(voucher.get("attachment_count") or 0)
    c.drawRightString(
        right_x,
        meta_y,
        f"凭证字号：{voucher.get('voucher_no') or ''}{page_suffix}   附单据：{att_count} 张",
    )

    # 3) 凭证核心表格（表头 + 6 行分录 + 1 行大写合计）
    col_widths = [52 * mm_unit, 38 * mm_unit, 33 * mm_unit, 28 * mm_unit, 28 * mm_unit]
    col_xs = [left_x]
    for w in col_widths:
        col_xs.append(col_xs[-1] + w)

    table_top = meta_y - 3 * mm_unit
    header_h = 8 * mm_unit
    row_h = 11.5 * mm_unit
    footer_h = 10 * mm_unit
    rows_per_voucher = 6
    table_bottom = table_top - header_h - row_h * rows_per_voucher - footer_h

    # 外框与底色
    c.setFillColor(colors.HexColor("#F3F4F6"))
    c.rect(left_x, table_top - header_h, box_w, header_h, stroke=0, fill=1)
    c.setStrokeColor(colors.HexColor("#374151"))
    c.setLineWidth(0.9)
    c.rect(left_x, table_bottom, box_w, table_top - table_bottom, stroke=1, fill=0)

    # 横线
    c.setLineWidth(0.45)
    c.line(left_x, table_top - header_h, right_x, table_top - header_h)
    for r_i in range(1, rows_per_voucher + 1):
        ry = table_top - header_h - r_i * row_h
        c.line(left_x, ry, right_x, ry)

    # 竖线（合计行跨前 3 列，竖线只画到倒数第 2 列边界）
    sum_top = table_bottom + footer_h
    for ci in range(1, len(col_xs) - 1):
        y_end = sum_top if ci < 3 else table_bottom
        c.line(col_xs[ci], table_top, col_xs[ci], y_end)

    # 表头文字
    headers = ("摘  要", "总账科目", "明细科目", "借方金额", "贷方金额")
    c.setFillColor(colors.HexColor("#111827"))
    c.setFont(font_name, 8.5)
    for idx_h, title in enumerate(headers):
        cx = (col_xs[idx_h] + col_xs[idx_h + 1]) / 2.0
        c.drawCentredString(cx, table_top - header_h + 2.5 * mm_unit, title)

    # 填充 6 行分录
    c.setFont(font_name, 7.8)
    for row_idx in range(rows_per_voucher):
        row_mid = table_top - header_h - (row_idx + 1) * row_h + 3.8 * mm_unit
        if row_idx < len(entries_slice):
            ent = entries_slice[row_idx]
            summary_txt = ent.get("summary") or voucher.get("description") or ""
            if page_idx > 1 and row_idx == 0:
                summary_txt = f"（承上页）{summary_txt}"
            elif page_idx < page_total and row_idx == rows_per_voucher - 1:
                summary_txt = f"{summary_txt}（接下页）"
            gl_subj, sub_subj = _split_subject(ent.get("account_code", ""), ent.get("account_name", ""))
            dr_val = float(ent.get("debit") or 0.0)
            cr_val = float(ent.get("credit") or 0.0)

            c.drawString(col_xs[0] + 1.8 * mm_unit, row_mid, _truncate_text(summary_txt, 22))
            c.drawString(col_xs[1] + 1.5 * mm_unit, row_mid, _truncate_text(gl_subj, 15))
            c.drawString(col_xs[2] + 1.5 * mm_unit, row_mid, _truncate_text(sub_subj, 13))
            if abs(dr_val) > 1e-6:
                c.drawRightString(col_xs[4] - 1.8 * mm_unit, row_mid, f"{dr_val:,.2f}")
            if abs(cr_val) > 1e-6:
                c.drawRightString(col_xs[5] - 1.8 * mm_unit, row_mid, f"{cr_val:,.2f}")

    # 4) 合计行（含人民币大写）
    total_dr = float(voucher.get("total_debit") or 0.0)
    total_cr = float(voucher.get("total_credit") or 0.0)
    sum_mid = table_bottom + 3.4 * mm_unit
    c.setFont(font_name, 8)
    if page_idx == page_total:
        rmb_upper = amount_to_rmb_upper(total_dr)
        c.drawString(col_xs[0] + 1.8 * mm_unit, sum_mid, f"合计（大写）：{_truncate_text(rmb_upper, 32)}")
        c.drawRightString(col_xs[4] - 1.8 * mm_unit, sum_mid, f"{total_dr:,.2f}")
        c.drawRightString(col_xs[5] - 1.8 * mm_unit, sum_mid, f"{total_cr:,.2f}")
    else:
        sub_dr = sum(float(e.get("debit") or 0.0) for e in entries_slice)
        sub_cr = sum(float(e.get("credit") or 0.0) for e in entries_slice)
        c.drawString(col_xs[0] + 1.8 * mm_unit, sum_mid, "本页小计（接下页）")
        c.drawRightString(col_xs[4] - 1.8 * mm_unit, sum_mid, f"{sub_dr:,.2f}")
        c.drawRightString(col_xs[5] - 1.8 * mm_unit, sum_mid, f"{sub_cr:,.2f}")

    # 5) 底部签字栏
    sign_y = table_bottom - 6.5 * mm_unit
    c.setFont(font_name, 7.8)
    c.setFillColor(colors.HexColor("#374151"))
    c.drawString(
        left_x,
        sign_y,
        "会计主管：________   记账：________   出纳：________   审核：________   制单：________",
    )
    c.restoreState()


def export_a4_vouchers_pdf(
    ledger_id: int,
    voucher_nos: Optional[list[str]] = None,
    *,
    year: Optional[int] = None,
    month: Optional[int] = None,
    filepath: Optional[str] = None,
) -> str:
    """导出标准中国会计 A4 竖排双联记账凭证套打 PDF（每页 2 张、带装订线/裁切线/人民币大写/自动续页）。

    Args:
        ledger_id: 核算账套 ID。
        voucher_nos: 可选指定打印的凭证号列表；省略时按 `year`/`month` 批量导出该期全部凭证。
        year: 可选筛选年份。
        month: 可选筛选月份。
        filepath: 可选输出 PDF 路径，省略时自动输出至 `%TEMP%/nivo_exports/`。

    Returns:
        生成的 PDF 文件绝对路径。
    """
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas as rl_canvas

    lid = int(ledger_id)
    ledger_info = LedgerService.get_by_id(lid) or {}
    company = str(ledger_info.get("company") or ledger_info.get("name") or "")
    ledger_name = str(ledger_info.get("name") or "")

    # 加载目标凭证及分录明细
    vouchers_with_entries: list[dict] = []
    if voucher_nos:
        for vno in voucher_nos:
            det = VoucherService.get_detail(lid, str(vno))
            if det:
                vouchers_with_entries.append(det)
    else:
        v_list = VoucherService.get_all(lid, year=year, month=month, limit=1000) or []
        # 装订顺序按日期升序、凭证号升序
        v_list = sorted(v_list, key=lambda x: (str(x.get("date") or ""), str(x.get("voucher_no") or "")))
        for item in v_list:
            det = VoucherService.get_detail(lid, item["voucher_no"])
            if det:
                vouchers_with_entries.append(det)

    if not vouchers_with_entries:
        raise ValueError("当前筛选范围内没有可套打的记账凭证")

    # 展开超 6 行分录的续页切片
    halves: list[tuple[dict, list[dict], int, int]] = []
    for v in vouchers_with_entries:
        entries = list(v.get("entries") or [])
        if not entries:
            halves.append((v, [], 1, 1))
            continue
        chunks = [entries[i : i + 6] for i in range(0, len(entries), 6)]
        total_p = len(chunks)
        for p_idx, ch in enumerate(chunks, 1):
            halves.append((v, ch, p_idx, total_p))

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    period_tag = f"{year}{month:02d}" if (year and month) else (str(year) if year else "all")
    out_path = _resolve_temp_pdf_path(f"A4记账凭证_{lid}_{period_tag}_{ts}.pdf", filepath=filepath)
    font_name = resolve_commercial_safe_cjk_font()

    page_w, page_h = A4
    c = rl_canvas.Canvas(out_path, pagesize=A4)
    c.setTitle("A4 规范记账凭证套打")

    for i in range(0, len(halves), 2):
        _draw_binding_margin(c, font_name, page_h, mm)
        _draw_cut_line(c, font_name, page_w, page_h / 2.0, mm)

        # 上半联
        v_top, e_top, p_top, tot_top = halves[i]
        _draw_single_voucher_half(
            c, font_name, v_top, e_top, company, ledger_name, p_top, tot_top, page_h - 6 * mm, mm
        )

        # 下半联（若存在）
        if i + 1 < len(halves):
            v_bot, e_bot, p_bot, tot_bot = halves[i + 1]
            _draw_single_voucher_half(
                c, font_name, v_bot, e_bot, company, ledger_name, p_bot, tot_bot, page_h / 2.0 - 5 * mm, mm
            )

        c.showPage()

    c.save()
    return out_path


def _dir_label(val: float, is_debit_normal: bool) -> tuple[str, float]:
    """根据科目余额正负与余额方向返回标准三栏式账簿方向字（借/贷/平）及绝对余额。"""
    if abs(val) < 0.005:
        return "平", 0.0
    if is_debit_normal:
        return ("借" if val > 0 else "贷"), abs(val)
    return ("贷" if val > 0 else "借"), abs(val)


def export_a4_ledger_pdf(
    ledger_id: int,
    year: int,
    month: int,
    *,
    account_code: Optional[str] = None,
    mode: str = "general",
    filepath: Optional[str] = None,
) -> str:
    """导出标准中国会计 A4 竖排三栏式总账/明细账装订打印 PDF（含装订线、页码、期初/本期/本年累计与承前过次页）。

    Args:
        ledger_id: 核算账套 ID。
        year: 会计年度。
        month: 会计月份（1–12）。
        account_code: 可选指定科目编码；`mode="detail"` 时必填或自动取首个有发生额科目，`mode="general"` 时可为空导出全部有余额/发生额科目。
        mode: 打印模式：`"general"`（总分类账）或 `"detail"`（明细分类账）。
        filepath: 可选输出 PDF 路径，省略时默认落盘至 `%TEMP%/nivo_exports/`。

    Returns:
        生成的 PDF 文件绝对路径。
    """
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas as rl_canvas

    lid = int(ledger_id)
    yr = int(year)
    mn = int(month)
    norm_mode = "detail" if str(mode or "general").strip().lower() == "detail" else "general"

    ledger_info = LedgerService.get_by_id(lid) or {}
    company = str(ledger_info.get("company") or ledger_info.get("name") or "")

    # 汇总需打印的科目分册列表
    balances = ReportService.get_account_balances(lid, yr, mn) or []
    bal_map = {str(b["account_code"]): b for b in balances}

    target_codes: list[str] = []
    if account_code:
        target_codes = [str(account_code).strip()]
    else:
        for b in balances:
            if any(
                abs(float(b.get(k) or 0)) > 0.005
                for k in ("opening_balance", "period_debit", "period_credit", "ytd_debit", "ytd_credit", "closing_balance")
            ):
                target_codes.append(str(b["account_code"]))
        if norm_mode == "detail" and target_codes:
            target_codes = target_codes[:1]

    if not target_codes:
        raise ValueError(f"{yr}年{mn:02d}月暂无可打印的账簿记录")

    # 按科目组装三栏式账页数据
    account_sections: list[dict] = []
    month_prefix = f"{yr:04d}-{mn:02d}"
    for code in target_codes:
        detail = AccountService.get_ledger(lid, code, yr, mn)
        if not detail:
            continue
        acct = detail["account"]
        is_debit_normal = acct["category"] in ("资产", "费用")
        opening = float(detail.get("opening_balance") or 0.0)
        entries = list(detail.get("entries") or [])

        # 拆出期初、当月明细与本年累计
        month_entries = [e for e in entries if str(e.get("date") or "").startswith(month_prefix)]
        prior_entries = [e for e in entries if not str(e.get("date") or "").startswith(month_prefix)]
        # 计算当月月初余额
        month_open = opening
        for pe in prior_entries:
            dr = float(pe.get("debit") or 0.0)
            cr = float(pe.get("credit") or 0.0)
            month_open += (dr - cr) if is_debit_normal else (cr - dr)
        month_open = round(month_open, 2)

        rows: list[dict] = []
        d_dir, d_abs = _dir_label(month_open, is_debit_normal)
        rows.append({
            "date": f"{yr:04d}-{mn:02d}-01",
            "voucher_no": "",
            "summary": "期初余额",
            "debit": 0.0,
            "credit": 0.0,
            "dir": d_dir,
            "balance": d_abs,
            "bold": True,
        })

        period_dr = 0.0
        period_cr = 0.0
        running = month_open
        for ent in month_entries:
            dr = float(ent.get("debit") or 0.0)
            cr = float(ent.get("credit") or 0.0)
            period_dr += dr
            period_cr += cr
            running = round(running + ((dr - cr) if is_debit_normal else (cr - dr)), 2)
            ed, ea = _dir_label(running, is_debit_normal)
            rows.append({
                "date": str(ent.get("date") or ""),
                "voucher_no": str(ent.get("voucher_no") or ""),
                "summary": str(ent.get("summary") or ent.get("voucher_desc") or ""),
                "debit": dr,
                "credit": cr,
                "dir": ed,
                "balance": ea,
                "bold": False,
            })

        # 本期合计与本年累计
        pd_dir, pd_abs = _dir_label(running, is_debit_normal)
        rows.append({
            "date": f"{yr:04d}-{mn:02d}",
            "voucher_no": "",
            "summary": "本期合计",
            "debit": round(period_dr, 2),
            "credit": round(period_cr, 2),
            "dir": pd_dir,
            "balance": pd_abs,
            "bold": True,
        })
        b_info = bal_map.get(code) or {}
        ytd_dr = float(b_info.get("ytd_debit") or sum(float(e.get("debit") or 0) for e in entries))
        ytd_cr = float(b_info.get("ytd_credit") or sum(float(e.get("credit") or 0) for e in entries))
        rows.append({
            "date": f"{yr:04d}累计",
            "voucher_no": "",
            "summary": "本年累计",
            "debit": round(ytd_dr, 2),
            "credit": round(ytd_cr, 2),
            "dir": pd_dir,
            "balance": pd_abs,
            "bold": True,
        })

        account_sections.append({
            "code": acct["code"],
            "name": acct["name"],
            "category": acct["category"],
            "rows": rows,
        })

    if not account_sections:
        raise ValueError(f"{yr}年{mn:02d}月未查询到对应科目账簿明细")

    # 预先分页以准确渲染「第 X 页 / 共 Y 页」以及多页「过次页 / 承前页」
    rows_per_page = 26
    pages: list[dict] = []
    for sec in account_sections:
        sec_rows = sec["rows"]
        if len(sec_rows) <= rows_per_page:
            pages.append({
                "code": sec["code"],
                "name": sec["name"],
                "rows": sec_rows,
            })
        else:
            body_cap = rows_per_page - 2  # 为承前页/过次页预留
            idx = 0
            carry_dr = 0.0
            carry_cr = 0.0
            carry_dir = "平"
            carry_bal = 0.0
            while idx < len(sec_rows):
                page_rows: list[dict] = []
                if idx > 0:
                    page_rows.append({
                        "date": "",
                        "voucher_no": "",
                        "summary": "承前页",
                        "debit": round(carry_dr, 2),
                        "credit": round(carry_cr, 2),
                        "dir": carry_dir,
                        "balance": carry_bal,
                        "bold": True,
                    })
                chunk = sec_rows[idx : idx + body_cap]
                for r in chunk:
                    page_rows.append(r)
                    if not r.get("bold"):
                        carry_dr += float(r.get("debit") or 0.0)
                        carry_cr += float(r.get("credit") or 0.0)
                    carry_dir = r["dir"]
                    carry_bal = float(r.get("balance") or 0.0)
                idx += len(chunk)
                if idx < len(sec_rows):
                    page_rows.append({
                        "date": "",
                        "voucher_no": "",
                        "summary": "过次页",
                        "debit": round(carry_dr, 2),
                        "credit": round(carry_cr, 2),
                        "dir": carry_dir,
                        "balance": carry_bal,
                        "bold": True,
                    })
                pages.append({
                    "code": sec["code"],
                    "name": sec["name"],
                    "rows": page_rows,
                })

    title_cn = "总 分 类 账" if norm_mode == "general" else "明 细 分 类 账"
    file_tag = "总账" if norm_mode == "general" else "明细账"
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = _resolve_temp_pdf_path(f"A4_{file_tag}_{lid}_{yr}{mn:02d}_{ts}.pdf", filepath=filepath)
    font_name = resolve_commercial_safe_cjk_font()

    page_w, page_h = A4
    c = rl_canvas.Canvas(out_path, pagesize=A4)
    c.setTitle(f"A4 {file_tag}装订打印")

    total_pages = len(pages)
    left_x = 23 * mm
    box_w = 179 * mm
    right_x = left_x + box_w
    col_widths = [22 * mm, 26 * mm, 51 * mm, 24 * mm, 24 * mm, 10 * mm, 22 * mm]
    col_xs = [left_x]
    for w in col_widths:
        col_xs.append(col_xs[-1] + w)
    headers = ("日期", "凭证字号", "摘  要", "借方", "贷方", "借/贷", "余额")

    for p_no, pg in enumerate(pages, 1):
        _draw_binding_margin(c, font_name, page_h, mm)

        # 标题与账页表头
        c.setFillColor(colors.HexColor("#111827"))
        c.setFont(font_name, 15)
        c.drawCentredString(left_x + box_w / 2.0, page_h - 18 * mm, title_cn)

        c.setFont(font_name, 8.2)
        c.drawString(left_x, page_h - 26 * mm, f"核算单位：{_truncate_text(company or '默认核算单位', 22)}")
        c.drawCentredString(left_x + box_w / 2.0, page_h - 26 * mm, f"科目：{pg['code']} {pg['name']}")
        c.drawRightString(right_x, page_h - 26 * mm, f"期间：{yr}年{mn:02d}月   第 {p_no} 页 / 共 {total_pages} 页")

        table_top = page_h - 30 * mm
        header_h = 8 * mm
        row_h = 8.4 * mm
        n_rows = len(pg["rows"])
        table_bottom = table_top - header_h - n_rows * row_h

        # 表头背景与边框
        c.setFillColor(colors.HexColor("#F3F4F6"))
        c.rect(left_x, table_top - header_h, box_w, header_h, stroke=0, fill=1)
        c.setStrokeColor(colors.HexColor("#374151"))
        c.setLineWidth(0.9)
        c.rect(left_x, table_bottom, box_w, table_top - table_bottom, stroke=1, fill=0)

        c.setLineWidth(0.4)
        c.line(left_x, table_top - header_h, right_x, table_top - header_h)
        for r_i in range(1, n_rows):
            ry = table_top - header_h - r_i * row_h
            c.line(left_x, ry, right_x, ry)
        for ci in range(1, len(col_xs) - 1):
            c.line(col_xs[ci], table_top, col_xs[ci], table_bottom)

        # 表头文字
        c.setFillColor(colors.HexColor("#111827"))
        c.setFont(font_name, 8.2)
        for idx_h, h_txt in enumerate(headers):
            cx = (col_xs[idx_h] + col_xs[idx_h + 1]) / 2.0
            c.drawCentredString(cx, table_top - header_h + 2.5 * mm, h_txt)

        # 行数据
        for r_idx, r in enumerate(pg["rows"]):
            row_bot = table_top - header_h - (r_idx + 1) * row_h
            if r.get("bold"):
                c.setFillColor(colors.HexColor("#F9FAFB"))
                c.rect(left_x + 0.3, row_bot + 0.3, box_w - 0.6, row_h - 0.6, stroke=0, fill=1)
            c.setFillColor(colors.HexColor("#111827"))
            c.setFont(font_name, 7.6)
            ty = row_bot + 2.6 * mm
            c.drawCentredString((col_xs[0] + col_xs[1]) / 2.0, ty, _truncate_text(r["date"], 12))
            c.drawCentredString((col_xs[1] + col_xs[2]) / 2.0, ty, _truncate_text(r["voucher_no"], 14))
            c.drawString(col_xs[2] + 1.5 * mm, ty, _truncate_text(r["summary"], 22))
            dr = float(r.get("debit") or 0.0)
            cr = float(r.get("credit") or 0.0)
            bal = float(r.get("balance") or 0.0)
            if abs(dr) > 1e-6:
                c.drawRightString(col_xs[4] - 1.5 * mm, ty, f"{dr:,.2f}")
            if abs(cr) > 1e-6:
                c.drawRightString(col_xs[5] - 1.5 * mm, ty, f"{cr:,.2f}")
            c.drawCentredString((col_xs[5] + col_xs[6]) / 2.0, ty, r["dir"])
            c.drawRightString(col_xs[7] - 1.5 * mm, ty, f"{bal:,.2f}")

        # 页脚
        c.setFont(font_name, 7.5)
        c.setFillColor(colors.HexColor("#6B7280"))
        c.drawString(left_x, 12 * mm, f"打印时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}")
        c.drawRightString(right_x, 12 * mm, f"第 {p_no} 页 / 共 {total_pages} 页")
        c.showPage()

    c.save()
    return out_path
