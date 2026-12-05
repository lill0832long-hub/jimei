# Nivo V2.1 Finance MCP Server 集成指南

> **协议标准**：Model Context Protocol（MCP）`2024-11-05`，JSON-RPC 2.0 over stdio（纯 Python 标准库实现，零新增第三方依赖）  
> **入口脚本**：`scripts/nivo_mcp_server.py`（核心逻辑：`app/mcp_server.py`）  
> **安全模型**：默认 **只读模式（Read-Only by Default）** + 强制账套隔离（`NIVO_MCP_LEDGER_ID`）+ 已结账期间防篡改硬锁

---

## 一、可用 MCP 工具清单

| 工具名称 | 访问级别 | 核心能力说明 |
| :--- | :---: | :--- |
| `nivo_ocr_parse_document` | 只读 | 调用离线 PaddleOCR + 2D Spatial KIE 解析发票（XML/OFD/PDF/照片）、扫描银行流水、回单小票或合同文档，并输出红章核验与 Few-Shot 科目推荐 |
| `nivo_query_financial_summary` | 只读 | 一键汇总指定账套与会计期间的资产负债、利润、现金流与发票税额核心指标 |
| `nivo_query_reports` | 只读 | 按需提取 `balance_sheet`、`income_statement`、`cash_flow`、`account_balances` 或 `trial_balance` 标准财务报表 |
| `nivo_analyze_financial_risks` | 只读 | 运行 12 项深度财务/税务/内控风险体检（含资产负债率、亏损、税负率、草稿积压、红章异常、往来集中度与连续下滑预警） |
| `nivo_search_knowledge` | 只读 | 混合检索（CJK BM25 + 可选 Embedding）内置财税法规与账套导入制度 PDF，强制返回 `[来源: 文档名 · 第N页]` 溯源引用 |
| `nivo_recommend_voucher_accounts` | 只读 | 结合账套历史已过账凭证 Few-Shot 记忆与智能做账规则，为指定销方/摘要推荐最佳借贷科目与税率 |
| `nivo_create_draft_voucher` | **受控写入（默认关闭）** | **仅当显式设置 `NIVO_MCP_ALLOW_DRAFT_WRITE=1` 时开放**；强制仅创建 `draft` 草稿凭证（绝不自动过账），并严格校验借贷平衡与已结账期间硬锁 |

---

## 二、客户端一键接入配置

### 1. Claude Desktop（`claude_desktop_config.json`）
```json
{
  "mcpServers": {
    "nivo-finance": {
      "command": "F:\\tools\\Python311\\python.exe",
      "args": ["-B", "E:\\ClaudeCode\\my-project\\scripts\\nivo_mcp_server.py"],
      "env": {
        "PYTHONPATH": "E:\\ClaudeCode\\my-project;E:\\ClaudeCode\\my-project\\.pip-packages",
        "NIVO_MCP_LEDGER_ID": "1",
        "NIVO_MCP_ALLOW_DRAFT_WRITE": "0"
      }
    }
  }
}
```

### 2. Cursor（`.cursor/mcp.json`）
```json
{
  "mcpServers": {
    "nivo-finance": {
      "command": "F:\\tools\\Python311\\python.exe",
      "args": ["-B", "E:\\ClaudeCode\\my-project\\scripts\\nivo_mcp_server.py"],
      "env": {
        "PYTHONPATH": "E:\\ClaudeCode\\my-project;E:\\ClaudeCode\\my-project\\.pip-packages",
        "NIVO_MCP_LEDGER_ID": "1",
        "NIVO_MCP_ALLOW_DRAFT_WRITE": "0"
      }
    }
  }
}
```

### 3. Antigravity（MCP Settings）
```json
{
  "nivo-finance": {
    "command": "F:\\tools\\Python311\\python.exe",
    "args": ["-B", "E:\\ClaudeCode\\my-project\\scripts\\nivo_mcp_server.py"],
    "env": {
      "PYTHONPATH": "E:\\ClaudeCode\\my-project;E:\\ClaudeCode\\my-project\\.pip-packages",
      "NIVO_MCP_LEDGER_ID": "1",
      "NIVO_MCP_ALLOW_DRAFT_WRITE": "0"
    }
  }
}
```

---

## 三、生产安全与运维红线

1. **账套隔离强制锁定**：在多账套部署中，务必为每个外部 AI 会话配置 `NIVO_MCP_LEDGER_ID=<目标账套ID>`；若调用方传入其他 `ledger_id`，服务端将立即拒绝并返回 `PermissionError` 脱敏提示。
2. **默认只读保护**：未显式开启 `NIVO_MCP_ALLOW_DRAFT_WRITE=1` 时，`tools/list` 不会暴露写入工具，且直接调用 `nivo_create_draft_voucher` 会被安全门禁拦截。
3. **草稿隔离与结账防篡改**：即使开启 `NIVO_MCP_ALLOW_DRAFT_WRITE=1`，MCP 仅允许写入 `draft` 草稿状态（必须经财务人员在 Nivo UI 中复核过账），且任何落入已结账会计期间的写请求均会被数据库事务层硬锁拒绝。
4. **测试与演练隔离**：本地调试请设置 `NIVO_DB_PATH=%TEMP%\nivo_mcp_test.db` 指向临时副本，切勿在开发调试时向生产 `finance_v2.db` 写入脏草稿。
