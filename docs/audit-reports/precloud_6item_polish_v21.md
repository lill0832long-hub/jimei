# Nivo V2.1 上云临门一脚「6 项必补加固包」全链路交付与三端烧机验收报告

- **基线版本**：`feature/quantum-ui` / `master` @ `cf11b29`
- **归档日期**：2026-12-05
- **品牌与标识**：`Nivo`（`VERSION = "2.1.0"`），`BRAND_NAME` 与 `finance-logo.svg` 零改动
- **授权变更规模**：精确 **25 个授权文件**（23 修改 + 2 新增，严格排除本地 `.claude/settings.local.json` 与 `memory/daily/daily-log.md`）
- **质量与三端结论**：全量 **22/22 套件 `222 passed / 1 skipped / 0 failed / 0 ResourceWarning`**；Chrome `1280×800` + 真 iOS WebKit 27.2（`390×844`）+ 物理安卓平板 `CUBE U78-E`（Android 6.0 / Firefox 143 竖横屏）**首轮即 100% 零缺陷 PASS（0 P0 / 0 P1 / 0 P2）**；生产库 `finance_v2.db` 零污染（`7,692,288 B`，SHA-256 `846B1655FA8F3FF066B8CB8EB90DDA8B5B9418DF4F5F899D95652FB88199A265`）。

---

## 一、6 项上云核心加固落地清单

### 1. 全角色个人自助改密 & 忘记密码短信找回
- **后端服务与接口**：
  - `app/services/auth_service.py`：新增 `AuthService.change_own_password(actor, old_password, new_password) -> dict`，校验旧密码与新密码强度（`>=8` 位含字母与数字且不可与原密码相同），bcrypt 落盘并**原子递增 `token_version`**（即刻作废其他设备旧 JWT/Cookie）、失效认证微缓存并写 `change_own_password` 审计日志。
  - `app/api_v1.py`：新增 `POST /api/v1/auth/password/change`（全内部角色可用、拦截 `client_portal` 返 `403`），成功后同步签发新令牌对与 `HttpOnly` `nivo_sess` Cookie，保障当前端不掉线。
  - `app/services/sms_service.py`、`app/services/registration_service.py`、`app/api_registration.py`：扩展 `POST /api/v1/auth/sms/send` 支持 `purpose="reset_password"`（含同号 60 秒冷却与 DB 持久化 IP 滑动窗口防刷）及 `"register"` 别名；新增 `RegistrationService.reset_password_by_sms(...)` 与 `POST /api/v1/auth/password/reset-sms`（支持多账号同号 `username` 消歧且未消歧时不耗码，重置后原子递增 `token_version`；**关闭公开注册时仍可用**）。
- **壳层与登录页交互**：
  - `app/components/ui_helpers.py`、`app/components/state.py`、`app/static/style/{header,sidebar,responsive}.css`：顶栏用户菜单（`#headerMenuChangePwd`）与移动端抽屉底部（`#drawerChangePwdBtn`，全宽 `>=44px`）面向全部已登录内部角色开放「修改我的密码」（Material Icon `vpn_key`，0 Emoji），三段式移动安全弹窗（`>=16px` 输入框）改密后经 `POST /api/v1/auth/exchange-cookie` 无感续期当前端 `HttpOnly` Cookie。
  - `app/pages/auth.py`、`app/static/style/login.css`：登录表单「记住我」旁新增「忘记密码？」入口与三段式短信重置密码弹窗。

### 2. 批量导入凭证到期只读与已结账期硬锁闭环
- `app/services/voucher_service.py`：升级 `VoucherService.import_from_excel(ledger_id, file_path, *, actor=None)`，传入 `actor` 时强制校验账套访问权、`EntitlementService.assert_write_allowed`（到期只读立即 `PermissionError` 拦写）与写权限，逐张凭证统一经 `VoucherService.create(..., actor=actor)` 落库（强制走已结账期硬锁、`MAX(seq)+1` 发号、`created_by` 与缓存失效，失败/已结账单据归集至 `result["errors"]`，`finally` 关闭 workbook 零句柄泄漏）。
- `app/pages/import_export.py`：`render_import()` 在到期只读态呈现只读锁卡并隐藏上传控件，`do_import()` 显式校验到期只读并透传 `actor=state.current_user`，并清理旧提示中的原始 Emoji。

### 3. 轻量 `GET /healthz` 探针与动态 Vault 安全标识
- `app/routes.py`：注册异步零 NiceGUI 会话开销的 `GET /healthz` 探针（执行 `SELECT 1` 探库，正常返 `200 {"status":"ok","db":"ok","version":VERSION,"uptime_seconds":...}`，异常返脱敏 `503`，响应头 `Cache-Control: no-store`，**绝不泄露数据库路径/密钥/异常栈**）；同步导出 `get_vault_display_tag()`（PostgreSQL 返 `CLOUD VAULT · POSTGRESQL`，生产 SQLite 返 `CLOUD VAULT · ENCRYPTED`，本地返 `LOCAL VAULT · ENCRYPTED`）。
- `app/pages/auth.py`：移除第 51 行硬编码 `LOCAL VAULT · SQLITE`，动态展示 `get_vault_display_tag()`。
- `deploy/install_linux_vps.sh` 与 `deploy/nginx.conf`：新增 `location = /healthz`（`access_log off`）反代与自检命令指向 `/healthz`。

### 4. 公网内测注册开关、协议/隐私政策与 ICP 备案页脚
- `app/services/registration_service.py`：新增 `get_public_register_mode()`（读 `NIVO_PUBLIC_REGISTER_MODE`，兼容 `NIVO_ALLOW_PUBLIC_SAAS_REGISTER`，默认策略 100% 兼容历史单测与生产最小暴露）、`is_public_register_enabled()` 与 `get_icp_footer_info()`（读 `NIVO_ICP_RECORD` / `NIVO_PSB_RECORD`）。
- `app/api_registration.py`：当 `NIVO_PUBLIC_REGISTER_MODE=closed` 时，`POST /api/v1/auth/register` 与注册类短信（`saas_register`/`register`）返回 `HTTP 403`（`当前处于定向内测阶段，暂未开放公开自助注册，请联系管理员开通账号`），同时保持 `reset_password` 与客户邀请码激活放行。
- `app/pages/auth.py`、`deploy/.env.production.example`、`deploy/install_linux_vps.sh`：注册弹窗接入 `is_public_register_enabled()`、`《用户服务协议》与《隐私政策》` 必选勾选框及中文法律阅读弹窗；登录页底部按配置渲染 ICP 备案外链（`https://beian.miit.gov.cn/`）与公安备案号（未配置零占位）。

### 5. 期初余额 Excel 模板下载与借贷平衡原子批量导入
- `app/services/account_service.py`：新增 `generate_opening_balance_template_bytes(ledger_id)`（预填当前账套全量启用科目表 + 填写说明双 Sheet `.xlsx`）、`preview_opening_balances_excel(ledger_id, raw_bytes, filename)`（支持 `.xlsx`/`.csv`、非法编码校验、备抵科目方向折算及分厘级借贷试算）、`batch_import_opening_balances(ledger_id, year, month, rows, *, actor=None, allow_unbalanced=False)`（强校验权限、到期只读与借贷平衡，单一 `get_write_db()` 事务原子 Upsert + 缓存失效 + 审计日志）。
- `app/pages/settings.py`：在「账套与期初 → 期初余额」新增「下载期初模板 (.xlsx)」与「Excel 批量导入期初」按钮及三段式预览核对弹窗（不平衡禁用确认并红示差额，平衡绿示一键原子写入）。

### 6. 平台管理员一键在线热备并下载 `.db.gz`
- `app/services/backup.py`（并在 `app/services/__init__.py` 导出）：新增 `create_hot_backup_gz_bytes(actor)`，仅限平台 `ROLE_ADMIN` + `backup_restore`（非 admin 抛 `PermissionError`），经 `sqlite3.Connection.backup()` 热备至 `%TEMP%` 压缩读入内存并在 `finally` 彻底清除临时文件，记录审计日志（PostgreSQL 模式返回引导使用 `deploy/backup_to_remote.sh` 的清晰提示）。
- `app/api_v1.py`：暴露 `GET /api/v1/admin/backup/download`（非 admin 必返 `403`，附 `Content-Disposition: attachment` 与 `Cache-Control: no-store`）。
- `app/pages/settings.py`：仅面向平台 `admin` 展示「平台数据库一键热备下载」卡片（Material Icon `cloud_download`，非 admin 严格不可见）。

---

## 二、全量自动化回归与三端烧机实测实证

| 验证维度 | 执行范围与环境 | 实测结果 |
|---|---|---|
| **新增专项测试** | `tests/test_precloud_launch_polish.py`（`-W error::ResourceWarning`，独立 `%TEMP%` 库） | **6/6 OK**（`0 ResourceWarning`） |
| **全量自动化回归** | **22/22 测试套件**（含新增 `test_precloud_launch_polish` + 全部既有 21 套件） | **`222 passed / 1 skipped / 0 failed / 0 ResourceWarning`**（`303.0s`） |
| **静态与前端预算** | `node --check app/static/script.js`、`tests/test_css_modules.py`、AST docstring | `script.js` 纯 ES5 `rc=0`；CSS **`43/1/0`**，全局 `!important = 649/735 <= 650`；AST 0 错 / 100% 中文 docstring |
| **部署脚本语法与演练** | `deploy/install_linux_vps.sh`（Git Bash） | 纯 LF（`crlf=0`）、`bash -n` `rc=0`、`--dry-run --port 9090 --enable-https` `rc=0` |
| **Chrome `1280×800` E2E** | 隔离端口 `8092`（全 6 项 E2E + 50 SPA + 20 Portal） | **100% PASS**：`/healthz` 200、ICP/协议/关闭注册、短信找回与出纳改密不掉线/旧 Token 401、过期只读锁导入、期初不平拦截与平衡写入、管理员实下 `291,462 B` 合法 `SQLite format 3` `.db.gz` 且非 admin 403；`0 console.error / 0 pageerror / 0 Traceback` |
| **真 iOS WebKit `390×844`** | Playwright WebKit 27.2（iPhone 14 视口，4 大弹窗红线） | **100% PASS**：忘记密码、协议阅读、抽屉改密、期初预览弹窗 **`0 <16px` 输入框、`0px` 横溢、`0` 模糊、`0` 底栏截断** |
| **物理安卓平板真机** | `CUBE U78-E`（Android 6.0 / Firefox 143，竖屏 `683×910dp` & 横屏 `910×683dp`，隔离端口 `8091`） | **100% PASS**：动态 Vault/ICP 页脚、忘记密码与协议弹窗、出纳抽屉改密成功且刷新在线（`token_version 1→2`）、管理员期初导入与一键热备（`289,820 B` 合法 `.db.gz`，非 admin 403）；**`GeckoConsole = 0`、`Traceback = 0`** |
| **生产库与现网零污染** | `finance_v2.db` 与现网 `8090`（PID `26572`） | `finance_v2.db` 保持 `7,692,288 B`（`ledgers=2, users=2, vouchers=40, max_id=248`，SHA-256 完全一致），`app/pages/exports/` 不存在 |

---

## 三、精确授权变更文件清单（25 个文件，基于 `cf11b29`）

- **后端服务、路由、接口与部署（14 个：13 改 + 1 新建）**：
  - `app/services/auth_service.py`、`app/services/sms_service.py`、`app/services/registration_service.py`、`app/services/voucher_service.py`、`app/services/account_service.py`、`app/services/backup.py`、`app/services/__init__.py`
  - `app/routes.py`、`app/api_v1.py`、`app/api_registration.py`
  - `deploy/install_linux_vps.sh`、`deploy/nginx.conf`、`deploy/.env.production.example`
  - `tests/test_precloud_launch_polish.py`（新建）
- **壳层与样式（5 个修改）**：
  - `app/components/state.py`、`app/components/ui_helpers.py`、`app/static/style/header.css`、`app/static/style/sidebar.css`、`app/static/style/responsive.css`
- **前端核心页面与样式（4 个修改）**：
  - `app/pages/auth.py`、`app/pages/import_export.py`、`app/pages/settings.py`、`app/static/style/login.css`
- **归档报告与目录树索引（2 个：1 改 + 1 新建）**：
  - `docs/audit-reports/precloud_6item_polish_v21.md`（新建）
  - `docs/TREE_INDEX.md`（幂等刷新收敛）
