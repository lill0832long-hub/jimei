"""Nivo V2.1 Finance MCP Server 独立命令行启动脚本（stdio JSON-RPC 2.0）。

用法：
    F:\\tools\\Python311\\python.exe -B scripts/nivo_mcp_server.py

可选安全控制环境变量：
- `NIVO_DB_PATH`：指定 SQLite 数据库路径（默认指向项目根 `finance_v2.db`）；
- `NIVO_MCP_LEDGER_ID`：强制锁定该 MCP 会话仅可访问的单一账套 ID（跨账套拒绝）；
- `NIVO_MCP_ALLOW_DRAFT_WRITE=1`：显式启用受控 `nivo_create_draft_voucher` 草稿写入工具（默认关闭只读）。
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
PIP_PKGS = ROOT / ".pip-packages"
if PIP_PKGS.is_dir() and str(PIP_PKGS) not in sys.path:
    sys.path.insert(0, str(PIP_PKGS))


def main() -> int:
    """配置 stderr 日志与 UTF-8 stdio 编码并启动 Nivo Finance MCP Server 主循环。"""
    # 严禁向 stdout 打印任何日志，确保 JSON-RPC 2.0 stdio 流 100% 洁净
    logging.basicConfig(
        level=logging.WARNING,
        stream=sys.stderr,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    from app.mcp_server import serve_stdio

    return serve_stdio(sys.stdin, sys.stdout)


if __name__ == "__main__":
    raise SystemExit(main())
