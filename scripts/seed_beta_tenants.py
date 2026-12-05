"""Nivo V2.1 种子内测批量开户与发卡密工具（默认安全演练，输出微信可直接转发的脱敏交接单）。

典型用法：
1. 零落库演练预览（不修改任何数据库文件）：
   `python -B scripts/seed_beta_tenants.py --dry-run`
2. 指向隔离库或云端新库正式批量开通 4 家内测企业（默认赠送 14 天多公司体验版 + 备用续费卡密）：
   `python -B scripts/seed_beta_tenants.py --db-path /opt/nivo/finance_v2.db --base-url https://finance.example.com --count 4`
"""
from __future__ import annotations

import argparse
from datetime import date
import json
import os
from pathlib import Path
import secrets
import sys
from typing import Optional

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# 预设 5 家典型中小微/代账内测种子画像（按 --count 取前 N 家）
_BETA_PROFILES: list[dict] = [
    {
        "tag": "种子1·多公司商贸老板",
        "username": "beta_boss_01",
        "display_name": "张总（星辰商贸集团）",
        "role": "boss",
        "account_mode": "multi",
        "plan_code": "trial",
        "backup_key_plan": "business",
        "ledgers": [
            {"company": "星辰供应链有限公司", "name": "星辰供应链总账", "standard": "small_business"},
            {"company": "星辰电商科技子公司", "name": "星辰电商账套", "standard": "small_business"},
        ],
    },
    {
        "tag": "种子2·全能小微企业主",
        "username": "beta_owner_02",
        "display_name": "李总（明德设计工作室）",
        "role": "tenant_admin",
        "account_mode": "single",
        "plan_code": "trial",
        "backup_key_plan": "pro",
        "ledgers": [
            {"company": "明德创意设计有限公司", "name": "明德设计账套", "standard": "small_business"},
        ],
    },
    {
        "tag": "种子3·多公司财务主管",
        "username": "beta_fm_03",
        "display_name": "王主管（华实制造集团）",
        "role": "finance_manager",
        "account_mode": "multi",
        "plan_code": "trial",
        "backup_key_plan": "business",
        "ledgers": [
            {"company": "华实精密制造有限公司", "name": "华实制造主账", "standard": "enterprise"},
            {"company": "华实进出口贸易有限公司", "name": "华实外贸账套", "standard": "small_business"},
            {"company": "华实工业服务有限公司", "name": "华实服务账套", "standard": "small_business"},
        ],
    },
    {
        "tag": "种子4·代账记账工作室",
        "username": "beta_agency_04",
        "display_name": "陈会计（信诚财税代账）",
        "role": "tenant_admin",
        "account_mode": "multi",
        "plan_code": "trial",
        "backup_key_plan": "agency",
        "ledgers": [
            {"company": "客商甲餐饮管理有限公司", "name": "客商甲代账", "standard": "small_business"},
            {"company": "客商乙信息咨询有限公司", "name": "客商乙代账", "standard": "small_business"},
        ],
    },
    {
        "tag": "种子5·单公司服务企业",
        "username": "beta_sme_05",
        "display_name": "周总（青禾咨询）",
        "role": "tenant_admin",
        "account_mode": "single",
        "plan_code": "trial",
        "backup_key_plan": "pro",
        "ledgers": [
            {"company": "青禾管理咨询有限公司", "name": "青禾咨询账套", "standard": "small_business"},
        ],
    },
]


def _random_password() -> str:
    """生成符合大小写字母+数字+符号强口令规则的易抄写初始密码。"""
    alphabet = "23456789abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ"
    tail = "".join(secrets.choice(alphabet) for _ in range(8))
    return f"Nivo#{tail}9"


def _render_wechat_handover(records: list[dict], base_url: str, dry_run: bool) -> str:
    """将批量开通的内测租户汇总渲染为可直接转发微信的 Markdown 交接单。"""
    lines = [
        f"# Nivo V2.1 种子内测开户交接单（{'演练预览 DRY-RUN' if dry_run else '已正式开通'}）",
        "",
        f"- **内测公网入口**：`{base_url}`",
        f"- **开通日期**：{date.today().isoformat()}",
        "- **体验承诺**：默认赠送 **14 天多公司体验版（5 套账套 / 10 成员 / 200 次月 OCR / 全功能开放）**；到期自动平滑转为**只读可导出保护模式**，绝不锁死历史账目。",
        "",
    ]
    for idx, rec in enumerate(records, 1):
        ledgers_txt = "、".join(f"{lg['company']}(ID:{lg.get('id', '待生成')})" for lg in rec["ledgers"])
        lines.extend([
            f"## {idx}. {rec['tag']} — {rec['display_name']}",
            f"- **登录账号**：`{rec['username']}`",
            f"- **初始密码**：`{rec['initial_password']}`（首次登录后请立即在「系统设置」修改密码）",
            f"- **账号角色 / 模式**：`{rec['role']}` / `{rec['account_mode']}`",
            f"- **已建企业账套**：{ledgers_txt}",
            f"- **当前套餐**：`{rec['plan_code']}`（{rec['duration_days']} 天）",
            f"- **备用正式激活卡密（{rec['backup_key_plan']}）**：`{rec['backup_license_key']}`",
            "",
        ])
    return "\n".join(lines)


def run_seed(
    *,
    db_path: Optional[str] = None,
    count: int = 4,
    duration_days: int = 14,
    backup_key_days: int = 90,
    base_url: str = "https://finance.example.com",
    dry_run: bool = False,
    output_md: Optional[str] = None,
) -> dict:
    """执行种子内测账号与备用激活卡密批量开通（支持 `--dry-run` 零落库演练）。"""
    n = max(1, min(len(_BETA_PROFILES), int(count)))
    selected = _BETA_PROFILES[:n]

    if dry_run:
        preview_records = []
        for prof in selected:
            preview_records.append({
                "tag": prof["tag"],
                "username": prof["username"],
                "display_name": prof["display_name"],
                "role": prof["role"],
                "account_mode": prof["account_mode"],
                "initial_password": "Nivo#<DRYRUN-RAND>9",
                "ledgers": list(prof["ledgers"]),
                "plan_code": prof["plan_code"],
                "duration_days": int(duration_days),
                "backup_key_plan": prof["backup_key_plan"],
                "backup_license_key": f"NIVO-{prof['backup_key_plan'].upper()}-DRY0-RUN0-0000",
            })
        handover = _render_wechat_handover(preview_records, base_url=base_url, dry_run=True)
        if output_md:
            Path(output_md).write_text(handover, encoding="utf-8")
        return {"dry_run": True, "count": len(preview_records), "records": preview_records, "handover_md": handover}

    if not db_path:
        raise ValueError("正式开户模式必须通过 --db-path 显式指定目标 SQLite 数据库路径，防止误触本地默认库")
    abs_db = str(Path(db_path).resolve())
    os.environ["NIVO_DB_PATH"] = abs_db
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{Path(abs_db).as_posix()}"

    import database.connection as db_conn
    db_conn.DB_PATH = abs_db
    db_conn.init_db()
    from app.models.schema_upgrade import ensure_customer_backend_schema
    ensure_customer_backend_schema(db_path=abs_db)

    from app.services import AccountService, AuthService, EntitlementService, LedgerService

    # 构造本地管理员上下文用于合法签发备用激活卡密
    admin_actor = {"id": 1, "username": "seed_admin", "role": "admin", "ledger_id": None}
    today = date.today()
    created_records: list[dict] = []

    existing_usernames = {str(u.get("username") or "") for u in (AuthService.get_all() or [])}
    for prof in selected:
        if prof["username"] in existing_usernames:
            raise ValueError(f"账号 '{prof['username']}' 已存在于目标库，为防覆盖已中止批量开户")

        lids: list[int] = []
        ledger_out: list[dict] = []
        for lg in prof["ledgers"]:
            lid = int(
                LedgerService.create(
                    name=lg["name"],
                    company=lg["company"],
                    currency="CNY",
                    fiscal_start=f"{today.year}-01-01",
                    fiscal_end=f"{today.year}-12-31",
                )
            )
            try:
                if len(AccountService.get_all(lid) or []) < 10:
                    AccountService.import_from_template(lid, lg["standard"])
            except Exception:
                pass
            lids.append(lid)
            ledger_out.append({**lg, "id": lid})

        init_pwd = _random_password()
        user = AuthService.create(
            prof["username"],
            init_pwd,
            role=prof["role"],
            ledger_id=lids[0],
            account_mode=prof["account_mode"],
            ledger_ids=lids,
            display_name=prof["display_name"],
        )
        EntitlementService.grant_trial_for_owner(
            int(user.id),
            days=int(duration_days),
            min_ledgers=len(lids),
            note=f"种子内测批次开户（{prof['tag']}）",
        )
        keys = EntitlementService.generate_license_keys(
            admin_actor,
            plan_code=prof["backup_key_plan"],
            duration_days=int(backup_key_days),
            count=1,
            batch_note=f"内测备用转正卡密：{prof['username']}",
        )
        created_records.append({
            "tag": prof["tag"],
            "user_id": int(user.id),
            "username": prof["username"],
            "display_name": prof["display_name"],
            "role": prof["role"],
            "account_mode": prof["account_mode"],
            "initial_password": init_pwd,
            "ledgers": ledger_out,
            "plan_code": prof["plan_code"],
            "duration_days": int(duration_days),
            "backup_key_plan": prof["backup_key_plan"],
            "backup_license_key": keys[0]["code"],
            "backup_license_prefix": keys[0]["code_prefix"],
        })

    db_conn.close_pooled_connections()
    handover = _render_wechat_handover(created_records, base_url=base_url, dry_run=False)
    if output_md:
        Path(output_md).write_text(handover, encoding="utf-8")
    return {"dry_run": False, "count": len(created_records), "records": created_records, "handover_md": handover}


def main(argv: Optional[list[str]] = None) -> int:
    """命令行入口：解析参数并输出内测开户结果与微信交接单。"""
    parser = argparse.ArgumentParser(description="Nivo V2.1 种子内测批量开户与发卡密工具")
    parser.add_argument("--db-path", default=None, help="目标 SQLite 数据库路径（正式模式必填）")
    parser.add_argument("--count", type=int, default=4, help="开通内测企业数量（1-5，默认 4）")
    parser.add_argument("--duration-days", type=int, default=14, help="初始体验版天数（默认 14）")
    parser.add_argument("--backup-key-days", type=int, default=90, help="随单赠送备用转正卡密天数（默认 90）")
    parser.add_argument("--base-url", default="https://finance.example.com", help="公网访问地址")
    parser.add_argument("--output-md", default=None, help="可选将微信交接单另存为 Markdown 文件")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出结构化结果")
    parser.add_argument("--dry-run", action="store_true", help="演练模式（不触碰任何数据库）")
    args = parser.parse_args(argv)

    res = run_seed(
        db_path=args.db_path,
        count=args.count,
        duration_days=args.duration_days,
        backup_key_days=args.backup_key_days,
        base_url=args.base_url,
        dry_run=args.dry_run,
        output_md=args.output_md,
    )
    if args.json:
        print(json.dumps({k: v for k, v in res.items() if k != "handover_md"}, ensure_ascii=False, indent=2))
    else:
        print(res["handover_md"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
