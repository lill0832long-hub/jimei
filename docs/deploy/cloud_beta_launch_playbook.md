# Nivo V2.1 精简公网云部署指南（Ubuntu/Debian 2C2G）与 2 周种子内测手册

> **适用规格**：Ubuntu 22.04 / 24.04 LTS 或 Debian 12 轻量云主机（**推荐 2C2G 生产默认规格**；1C1G 需配合 2GB Swap + `NIVO_OCR_THREADS=1` 运行，详见 `docs/audit-reports/full_v21_security_compat_stress_report.md`）。  
> **架构极简无容器负担**：直接运行 `systemd (非 root nivo 用户)` + `Python 3.11 venv` + `SQLite WAL (支持无缝切 PostgreSQL)` + `Nginx WebSocket & Let's Encrypt HTTPS` + `每日 03:15 热备异地同步`。

---

## 一、5 分钟公网云一键部署流程

### 1.1 准备条件
- 一台 2C2G Ubuntu 22.04/24.04 或 Debian 12 云主机（开放安全组入站端口：**`22`（SSH）、`80`、`443`**；**切勿**对公网直接暴露 `8090` 端口）。
- 一个已将 `A` 记录解析到云主机公网 IP 的域名（例如 `finance.example.com`）。

### 1.2 一键安装（含自动补 2GB Swap + 随机密钥 + HTTPS + 每日热备）
```bash
# 1) 拉取项目代码（或上传代码压缩包解压）
git clone <你的仓库地址> /tmp/nivo-src
cd /tmp/nivo-src

# 2) 可选先演练确认全部步骤（零改动系统）
bash deploy/install_linux_vps.sh --domain finance.example.com --enable-https --dry-run

# 3) 正式一键安装部署
sudo bash deploy/install_linux_vps.sh \
  --domain finance.example.com \
  --email admin@example.com \
  --enable-https
```

### 1.3 上线后 30 秒必检清单
```bash
# 1) 服务在线与内存检查
sudo systemctl status nivo --no-pager

# 2) HTTPS 首页 200 与边缘敏感路径 404 防护验证
curl -I https://finance.example.com/
curl -I https://finance.example.com/.env          # 必须返回 404
curl -I https://finance.example.com/finance_v2.db # 必须返回 404

# 3) 查看自动生成的首次管理员初始密码（登录后请立即在系统设置改密）
sudo grep NIVO_INIT_ADMIN_PASSWORD /opt/nivo/.env
```

### 1.4 每日异地热备（Cloudflare R2 10GB 免费零成本方案）
安装脚本已自动注册 `/etc/cron.d/nivo-backup`（每日 03:15 热备并保留 14 天本地滚动归档）。如需同步至免费 10GB Cloudflare R2 / S3 / OSS：
```bash
# 在 /opt/nivo/.env 追加任一异地配置（rclone 优先）：
NIVO_BACKUP_RCLONE_REMOTE=r2:nivo-prod-backups/daily
# 或 S3/R2 CLI：
# NIVO_BACKUP_S3_BUCKET=nivo-prod-backups
# NIVO_BACKUP_S3_ENDPOINT=https://<account_id>.r2.cloudflarestorage.com

# 手工演练 + 实跑一次验证
sudo -u nivo bash /opt/nivo/deploy/backup_to_remote.sh --dry-run
sudo -u nivo bash /opt/nivo/deploy/backup_to_remote.sh
```

### 1.5 日常版本升级与回滚
```bash
# 升级：先热备 -> 同步代码 -> 装增量依赖 -> 平滑重启
sudo -u nivo bash /opt/nivo/deploy/backup_to_remote.sh
sudo rsync -a --exclude '.env' --exclude '.nivo_secret' --exclude 'finance_v2.db*' --exclude 'data/' --exclude 'backups/' /tmp/nivo-src/ /opt/nivo/
sudo -u nivo /opt/nivo/.venv/bin/pip install --no-cache-dir -r /opt/nivo/requirements.txt
sudo systemctl restart nivo
```

---

## 二、商业套餐与卡密运营速查

| 套餐档位 | 编码 | 默认周期 | 账套上限 | 成员上限 | 月度 OCR | 客户门户 / MCP / 集团驾驶舱 |
|---|---|---|---|---|---|---|
| **多公司体验版** | `trial` | 14 天（新注册自动赠送） | 5 套 | 10 人 | 200 次 | 全部开放 |
| **免费基础版** | `free` | 永久 | 1 套 | 1 人 | 20 次 | 关闭（仅基础记账与报表） |
| **专业单公司版** | `pro` | 365 天 | 1 套 | 3 人 | 300 次 | 开门户、MCP；无集团驾驶舱 |
| **多公司集团版** | `business` | 365 天 | 5 套 | 10 人 | 不限 | 全部开放（含集团总览驾驶舱） |
| **财税代账机构版** | `agency` | 365 天 | 50 套 | 不限 | 不限 | 全部开放 |

- **到期只读保护承诺**：体验版或正式套餐到期后自动转为「只读可导出保护模式」——**历史凭证、报表、账簿、审计日志及 PDF/Excel 导出永久可用**，仅温和拦截新增写入并引导在「系统设置 → 套餐与卡密」输入管理员签发的 HMAC 卡密（`NIVO-BIZ-XXXX-XXXX-XXXX`）即时解锁恢复。
- **管理员发卡与代客调配**：以 `admin` 登录进入「系统设置 → 套餐与卡密」即可批量签发卡密（库内仅存 SHA-256 哈希，明文仅生成瞬间展示）、一键作废未使用卡密或直接为任意企业手动调整套餐/延期。

---

## 三、2 周种子内测 SOP（3–5 家真实小微 / 多公司老板 / 代账会计）

### 3.1 第 0 天：一键批开内测账号与微信交接单
```bash
# 先预览交接单格式（零触库）
/opt/nivo/.venv/bin/python -B /opt/nivo/scripts/seed_beta_tenants.py \
  --dry-run --count 4 --base-url https://finance.example.com

# 正式批开 4 家种子企业（自动赠 14 天体验版 + 1 张 90 天备用转正卡密）
sudo -u nivo /opt/nivo/.venv/bin/python -B /opt/nivo/scripts/seed_beta_tenants.py \
  --db-path /opt/nivo/finance_v2.db \
  --count 4 \
  --base-url https://finance.example.com \
  --output-md /tmp/nivo_beta_handover.md
```

### 3.2 两周跟进节奏
- **第 1–3 天（破冰入账）**：协助每家内测用户完成 1 张红章发票拍照/数电 XML 识别入账、1 份扫描银行流水 PDF 对账、1 次多公司「集团总览驾驶舱」查数与 Excel 导出。
- **第 4–7 天（真实协作）**：引导多公司老板开通 1 名财务主管或会计·出纳账号，实测「制单 ≠ 审核」红线与外部客户自助门户 `/portal` 传票对账。
- **第 8–11 天（痛点迭代）**：收集下方 10 项高频痛点反馈表，优先修复影响真实记账效率的 Top 3 阻塞点。
- **第 12–14 天（体验转正）**：观察体验期倒计时提醒与到期只读保护心态反馈，核销内测备用卡密或完成首批付费转化。

---

## 四、《Nivo 种子内测 10 项高频痛点反馈收集表》

| 序号 | 调研维度 | 关键问题（发给内测用户填写 / 语音访谈记录） | 评分 (1–5) | 具体场景与改进建议 |
|---:|---|---|---:|---|
| 1 | **首登与建账** | 从收到链接到建好公司账套、录入第一张凭证花了多久？哪一步最卡壳？ | /5 | |
| 2 | **发票 OCR 与红章** | 手机拍模糊发票/数电 XML/OFD 自动识别的字段和借贷科目准确吗？ | /5 | |
| 3 | **银行流水对账** | 扫描版银行流水 PDF 表格抽取和一键自动勾对是否省掉了手工核对？ | /5 | |
| 4 | **多公司集团总览** | 老板在手机/平板看「集团总览驾驶舱」时，最缺哪 1–2 个经营指标？ | /5 | |
| 5 | **制单 ≠ 审核内控** | 多人协作下审核/过账/红冲流转是否顺手？小微单人自审开关是否易找？ | /5 | |
| 6 | **A4 凭证与账簿打印** | 导出的 A4 双半联记账凭证 PDF 与三栏明细账能否直接装订归档？ | /5 | |
| 7 | **外部客户门户** | 客户在微信/手机浏览器打开 `/portal` 传票、确认对账单是否无障碍？ | /5 | |
| 8 | **手机与平板手感** | 在 iPhone / 安卓手机或旧平板上点按钮、输金额、切页有没有卡顿或遮挡？ | /5 | |
| 9 | **AI 副驾驶实用度** | 问财务风险体检、查账龄或传公司报销制度 PDF 问答，回答是否可信实用？ | /5 | |
| 10 | **付费意愿与定价** | 14 天体验到期后，哪一档套餐（专业版/多公司版/代账版）和价格最愿意买单？ | /5 | |
