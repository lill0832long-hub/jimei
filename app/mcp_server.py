"""Nivo V2.1 Finance MCP Server（纯标准库 JSON-RPC 2.0 over stdio）。

严格遵循 Model Context Protocol（MCP）stdio 传输协议（零新增重依赖）：
- 协议方法：`initialize`、`notifications/initialized`、`ping`、`tools/list`、`tools/call`；
- 严格账套隔离：配置 `NIVO_MCP_LEDGER_ID` 后仅允许访问授权账套，跨账套调用立即拒绝；
- 默认只读安全门禁：
  - 默认开放 6 项只读财务与 OCR 工具：`nivo_ocr_parse_document`、`nivo_query_financial_summary`、
    `nivo_query_reports`、`nivo_analyze_financial_risks`、`nivo_search_knowledge`、
    `nivo_recommend_voucher_accounts`；
  - 受控写入工具 `nivo_create_draft_voucher` 默认禁用；仅当显式设置 `NIVO_MCP_ALLOW_DRAFT_WRITE=1`
    时才开放，且严格限定仅生成 `draft` 草稿凭证（绝不自动过账）并强制校验期末已结账硬锁。
"""
from __future__ import annotations

import base64
import datetime
import json
import logging
import os
import sys
from pathlib import Path
from typing import IO, Optional

from app.repository.ai_repository import (
    invalidate_learned_memory,
    recommend_accounts_for_document,
)
from app.services import (
    LedgerService,
    ReportService,
    VoucherService,
    analysis_service,
    knowledge_service,
)
from app.services._cache import invalidate_ledger_cache
from app.services.ai_copilot_service import copilot_service
from app.utils.error_messages import friendly_error
from app.version import VERSION as _APP_VERSION

logger = logging.getLogger(__name__)

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "nivo-finance-mcp"

_READONLY_TOOL_DEFS: list[dict] = [
    {
        "name": "nivo_ocr_parse_document",
        "description": "使用离线 PaddleOCR 与 2D Spatial KIE 解析数电票（XML/OFD/PDF/照片）、扫描银行流水、回单小票或合同文档，并执行红章核验与 Few-Shot 科目推荐。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ledger_id": {"type": "integer", "description": "目标账套 ID（如已配置 NIVO_MCP_LEDGER_ID 可省略）"},
                "filename": {"type": "string", "description": "原始文件名（含扩展名，如 invoice.jpg / doc.pdf）"},
                "content_base64": {"type": "string", "description": "文件原始字节流的 Base64 编码"},
                "file_path": {"type": "string", "description": "可选本地可读文件路径（与 content_base64 二选一）"},
            },
            "required": ["filename"],
        },
    },
    {
        "name": "nivo_query_financial_summary",
        "description": "查询指定账套与会计期间的核心财务概览（总资产/负债/权益、收入/净利润、现金流与发票汇总）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ledger_id": {"type": "integer", "description": "账套 ID"},
                "year": {"type": "integer", "description": "年份，默认当前年"},
                "month": {"type": "integer", "description": "月份（1-12），默认当前月"},
            },
        },
    },
    {
        "name": "nivo_query_reports",
        "description": "查询指定账套的标准财务报表（资产负债表、利润表、现金流量表、科目余额表、试算平衡表）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ledger_id": {"type": "integer", "description": "账套 ID"},
                "report_type": {
                    "type": "string",
                    "enum": ["balance_sheet", "income_statement", "cash_flow", "account_balances", "trial_balance"],
                    "description": "报表类型",
                },
                "year": {"type": "integer", "description": "年份"},
                "month": {"type": "integer", "description": "月份（1-12）"},
                "method": {"type": "string", "enum": ["direct", "indirect"], "description": "现金流量表方法"},
            },
            "required": ["report_type"],
        },
    },
    {
        "name": "nivo_analyze_financial_risks",
        "description": "执行 12 项深度财务风险体检（资产负债率、亏损、净利率、负现金、应收占比、试算平衡、草稿积压、增值税税负率、发票与印章风险、往来集中度、连续下滑）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ledger_id": {"type": "integer", "description": "账套 ID"},
                "year": {"type": "integer", "description": "年份"},
                "month": {"type": "integer", "description": "月份（1-12）"},
            },
        },
    },
    {
        "name": "nivo_search_knowledge",
        "description": "在混合检索财税知识库（内置中国会计准则与税法 + 账套导入企业制度 PDF）中检索并返回带页码溯源引用 [来源: 文档名 · 第N页]。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ledger_id": {"type": "integer", "description": "账套 ID"},
                "query": {"type": "string", "description": "财税法规或制度检索问题"},
                "limit": {"type": "integer", "description": "返回条数，默认 5"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "nivo_recommend_voucher_accounts",
        "description": "结合账套历史已过账凭证 Few-Shot 记忆与智能做账规则，为指定销方/摘要推荐最佳借贷科目与税率。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ledger_id": {"type": "integer", "description": "账套 ID"},
                "seller_name": {"type": "string", "description": "销方或对方户名"},
                "summary": {"type": "string", "description": "业务摘要或商品服务说明"},
                "amount": {"type": "number", "description": "业务金额（元）"},
                "invoice_type": {"type": "string", "enum": ["input", "output"], "description": "可选进项/销项方向"},
            },
            "required": ["summary"],
        },
    },
]

_WRITE_DRAFT_TOOL_DEF: dict = {
    "name": "nivo_create_draft_voucher",
    "description": "【受控写入·需 NIVO_MCP_ALLOW_DRAFT_WRITE=1】在未结账会计期间创建一条平衡的草稿（draft）记账凭证，绝不自动过账。",
    "inputSchema": {
        "type": "object",
        "properties": {
            "ledger_id": {"type": "integer", "description": "账套 ID"},
            "date": {"type": "string", "description": "凭证日期 YYYY-MM-DD"},
            "description": {"type": "string", "description": "凭证摘要"},
            "entries": {
                "type": "array",
                "description": "平衡的借贷分录数组（至少 2 条）",
                "items": {
                    "type": "object",
                    "properties": {
                        "account_code": {"type": "string"},
                        "account_name": {"type": "string"},
                        "debit": {"type": "number"},
                        "credit": {"type": "number"},
                        "summary": {"type": "string"},
                    },
                    "required": ["account_code", "account_name"],
                },
            },
        },
        "required": ["date", "description", "entries"],
    },
}


def is_draft_write_enabled() -> bool:
    """检查是否已显式通过环境变量 `NIVO_MCP_ALLOW_DRAFT_WRITE=1` 启用受控草稿写入。"""
    return (os.getenv("NIVO_MCP_ALLOW_DRAFT_WRITE") or "0").strip().lower() in ("1", "true", "yes")


def resolve_authorized_ledger_id(requested_ledger_id: Optional[int] = None) -> int:
    """按严格账套隔离策略校验并解析当前 MCP 调用允许操作的账套 ID。"""
    locked_env = (os.getenv("NIVO_MCP_LEDGER_ID") or "").strip()
    if locked_env:
        locked_id = int(locked_env)
        if requested_ledger_id is not None and int(requested_ledger_id) != locked_id:
            raise PermissionError(f"账套隔离拦截：当前 MCP 会话仅授权访问账套 {locked_id}，禁止跨账套访问 {requested_ledger_id}")
        return locked_id

    if requested_ledger_id is not None:
        return int(requested_ledger_id)

    ledgers = LedgerService.get_all() or []
    if not ledgers:
        raise ValueError("当前数据库尚未初始化任何账套")
    first = ledgers[0]
    return int(first["id"] if isinstance(first, dict) else getattr(first, "id"))


def _resolve_period(args: dict) -> tuple[int, int]:
    """从工具参数中解析会计年度与月份（默认当前本地年月）。"""
    today = datetime.date.today()
    yr = int(args.get("year") or today.year)
    mn = int(args.get("month") or today.month)
    if not (1 <= mn <= 12):
        raise ValueError(f"月份必须介于 1 至 12 之间，当前为 {mn}")
    return yr, mn


def list_mcp_tools() -> list[dict]:
    """返回当前安全门禁下对外部 MCP 客户端公开的工具列表。"""
    tools = list(_READONLY_TOOL_DEFS)
    if is_draft_write_enabled():
        tools.append(_WRITE_DRAFT_TOOL_DEF)
    return tools


def execute_mcp_tool(tool_name: str, arguments: Optional[dict] = None) -> dict:
    """执行指定 MCP 工具并返回标准化结果字典（严格账套隔离 + 默认只读门禁 + 结账硬锁）。"""
    args = arguments if isinstance(arguments, dict) else {}
    req_lid = args.get("ledger_id")
    lid = resolve_authorized_ledger_id(int(req_lid) if req_lid is not None else None)

    if tool_name == "nivo_ocr_parse_document":
        fname = str(args.get("filename") or "document")
        b64 = args.get("content_base64")
        fpath = args.get("file_path")
        if b64:
            content = base64.b64decode(str(b64))
        elif fpath:
            p = Path(str(fpath)).resolve()
            if not p.is_file():
                raise FileNotFoundError(f"指定待解析文件不存在: {fname}")
            content = p.read_bytes()
        else:
            raise ValueError("必须提供 content_base64 或 file_path 参数")
        res = copilot_service.process_chat_document(lid, fname, content)
        return {
            "ledger_id": lid,
            "doc_kind": res["doc_kind"],
            "reply": res["reply"],
            "action_cards": res["action_cards"],
            "elapsed_ms": res["elapsed_ms"],
        }

    if tool_name == "nivo_query_financial_summary":
        yr, mn = _resolve_period(args)
        bs_data, _, _ = copilot_service.execute_tool("query_balance_sheet", {}, ledger_id=lid, year=yr, month=mn)
        inc_data, _, _ = copilot_service.execute_tool("query_income_statement", {}, ledger_id=lid, year=yr, month=mn)
        cf_data, _, _ = copilot_service.execute_tool("query_cash_flow", {"method": "direct"}, ledger_id=lid, year=yr, month=mn)
        inv_data, _, _ = copilot_service.execute_tool("query_invoice_summary", {}, ledger_id=lid, year=yr, month=mn)
        return {
            "ledger_id": lid,
            "period": f"{yr:04d}-{mn:02d}",
            "balance_sheet": bs_data,
            "income_statement": inc_data,
            "cash_flow": cf_data,
            "invoices": inv_data,
        }

    if tool_name == "nivo_query_reports":
        yr, mn = _resolve_period(args)
        rtype = str(args.get("report_type") or "").strip()
        if rtype == "balance_sheet":
            return {"ledger_id": lid, "period": f"{yr:04d}-{mn:02d}", "data": ReportService.get_balance_sheet(lid, yr, mn)}
        if rtype == "income_statement":
            return {"ledger_id": lid, "period": f"{yr:04d}-{mn:02d}", "data": ReportService.get_income_statement(lid, yr, mn)}
        if rtype == "cash_flow":
            method = str(args.get("method") or "direct")
            return {"ledger_id": lid, "period": f"{yr:04d}-{mn:02d}", "data": ReportService.get_cash_flow_statement(lid, yr, mn, method=method)}
        if rtype == "account_balances":
            return {"ledger_id": lid, "period": f"{yr:04d}-{mn:02d}", "data": ReportService.get_account_balances(lid, yr, mn)}
        if rtype == "trial_balance":
            tb_data, _, _ = copilot_service.execute_tool("check_trial_balance", {}, ledger_id=lid, year=yr, month=mn)
            return {"ledger_id": lid, "data": tb_data}
        raise ValueError(f"不支持的报表类型: {rtype}")

    if tool_name == "nivo_analyze_financial_risks":
        yr, mn = _resolve_period(args)
        rep = analysis_service.analyze_period(lid, yr, mn)
        return {"ledger_id": lid, "period": f"{yr:04d}-{mn:02d}", **rep}

    if tool_name == "nivo_search_knowledge":
        q = str(args.get("query") or "").strip()
        lim = int(args.get("limit") or 5)
        hits = knowledge_service.search(q, limit=lim, ledger_id=lid)
        return {
            "ledger_id": lid,
            "query": q,
            "count": len(hits),
            "hits": [
                {
                    "title": h["title"],
                    "category": h["category"],
                    "page": h["page"],
                    "citation": h["citation"],
                    "score": h["score"],
                    "content": h["content"],
                }
                for h in hits
            ],
        }

    if tool_name == "nivo_recommend_voucher_accounts":
        rec = recommend_accounts_for_document(
            lid,
            seller_name=str(args.get("seller_name") or ""),
            summary=str(args.get("summary") or ""),
            amount=float(args.get("amount") or 0.0),
            invoice_type=args.get("invoice_type"),
        )
        return {"ledger_id": lid, **rec}

    if tool_name == "nivo_create_draft_voucher":
        if not is_draft_write_enabled():
            raise PermissionError(
                "默认只读安全门禁已开启：禁止写入凭证。如需允许生成草稿凭证，请显式设置环境变量 NIVO_MCP_ALLOW_DRAFT_WRITE=1"
            )
        v_date = str(args.get("date") or "").strip()
        v_desc = str(args.get("description") or "").strip()
        entries = list(args.get("entries") or [])
        if not v_date or not v_desc or len(entries) < 2:
            raise ValueError("创建草稿凭证必须提供有效 date、description 及至少 2 条平衡分录")
        # 严禁通过 MCP 自动过账：强制 status='draft'，并由 VoucherService/Repository 校验借贷平衡与已结账硬锁
        voucher = VoucherService.create(
            lid,
            v_date,
            v_desc,
            entries,
            status="draft",
        )
        invalidate_ledger_cache(lid)
        invalidate_learned_memory(lid)
        return {
            "ledger_id": lid,
            "voucher_id": getattr(voucher, "id", None),
            "voucher_no": getattr(voucher, "voucher_no", str(voucher)),
            "status": getattr(voucher, "status", "draft"),
            "date": v_date,
            "description": v_desc,
        }

    raise ValueError(f"未知的 MCP 工具名称: {tool_name}")


def handle_jsonrpc_request(message: dict) -> Optional[dict]:
    """处理单条 MCP JSON-RPC 2.0 请求并返回响应字典（通知类消息返回 None）。"""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return {
            "jsonrpc": "2.0",
            "id": message.get("id") if isinstance(message, dict) else None,
            "error": {"code": -32600, "message": "无效的 JSON-RPC 2.0 请求结构"},
        }

    method = str(message.get("method") or "")
    req_id = message.get("id")
    params = message.get("params") if isinstance(message.get("params"), dict) else {}

    # 无 id 的通知消息（如 notifications/initialized）按规范静默处理不回复
    if req_id is None and method.startswith("notifications/"):
        return None

    try:
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {
                        "tools": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": SERVER_NAME,
                        "version": _APP_VERSION,
                    },
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": list_mcp_tools()},
            }

        if method == "tools/call":
            t_name = str(params.get("name") or "").strip()
            t_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            try:
                data = execute_mcp_tool(t_name, t_args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {"type": "text", "text": json.dumps(data, ensure_ascii=False)},
                        ],
                        "isError": False,
                    },
                }
            except Exception as exc:
                safe_msg = friendly_error(exc, f"调用 MCP 工具 {t_name}", logger_obj=logger)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {"type": "text", "text": json.dumps({"error": safe_msg}, ensure_ascii=False)},
                        ],
                        "isError": True,
                    },
                }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"未实现的方法: {method}"},
        }
    except Exception as exc:
        safe_msg = friendly_error(exc, "MCP 请求处理", logger_obj=logger)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32603, "message": safe_msg},
        }


def _read_next_jsonrpc_message(stdin: IO[str]) -> Optional[dict]:
    """从 stdio 读取下一条 JSON-RPC 消息（同时兼容换行分隔 JSON 与 Content-Length 帧头）。"""
    while True:
        line = stdin.readline()
        if line == "":
            return None
        stripped = line.strip()
        if not stripped:
            continue

        # 兼容 LSP/MCP Content-Length 帧格式
        if stripped.lower().startswith("content-length:"):
            length = int(stripped.split(":", 1)[1].strip())
            while True:
                hdr_line = stdin.readline()
                if hdr_line in ("", "\r\n", "\n"):
                    break
            body = stdin.read(length)
            return json.loads(body) if body else None

        return json.loads(stripped)


def serve_stdio(stdin: Optional[IO[str]] = None, stdout: Optional[IO[str]] = None) -> int:
    """启动标准 MCP stdio 主循环，持续处理来自外部 AI 客户端的 JSON-RPC 2.0 请求。"""
    in_stream = stdin or sys.stdin
    out_stream = stdout or sys.stdout
    while True:
        try:
            msg = _read_next_jsonrpc_message(in_stream)
        except json.JSONDecodeError as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"JSON 解析错误: {exc.msg}"},
            }
            out_stream.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
            out_stream.flush()
            continue
        except Exception:
            break

        if msg is None:
            break

        resp = handle_jsonrpc_request(msg)
        if resp is not None:
            out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out_stream.flush()
    return 0
