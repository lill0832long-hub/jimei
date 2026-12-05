#!/usr/bin/env bash
# ==============================================================================
# Nivo V2.1 — Ubuntu 22.04/24.04 & Debian 12 (2C2G 轻量云主机) 一键精简部署脚本
# 功能：
#   1. 检测内存并在 <3.5GB 且无 Swap 时自动创建 2GB 持久 Swap（防 OCR 瞬时 OOM）
#   2. 安装精简系统依赖、创建非 root 专用账户 nivo、初始化 Python 虚拟环境
#   3. 自动生成 64 位随机 NIVO_JWT_SECRET 与管理员初始强口令写入 /opt/nivo/.env (600)
#   4. 安装安全加固版 systemd 服务 (nivo.service) 与 Nginx WebSocket/HTTPS 反代配置
#   5. 写入每日 03:15 定时热备 cron 任务（调用 deploy/backup_to_remote.sh）
# 用法：
#   sudo bash deploy/install_linux_vps.sh --domain finance.example.com --email admin@example.com --enable-https
#   bash deploy/install_linux_vps.sh --dry-run
# ==============================================================================
set -euo pipefail

APP_DIR="/opt/nivo"
APP_USER="nivo"
APP_PORT="8090"
DOMAIN=""
EMAIL=""
ENABLE_HTTPS=0
DRY_RUN=0
SWAP_SIZE_MB=2048
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

log() {
    printf '[NIVO-DEPLOY] %s\n' "$*"
}

run_cmd() {
    if [[ "${DRY_RUN}" -eq 1 ]]; then
        printf '[DRY-RUN] %s\n' "$*"
    else
        eval "$@"
    fi
}

usage() {
    cat <<'EOF'
用法: bash deploy/install_linux_vps.sh [选项]
  --app-dir DIR       部署安装目录（默认: /opt/nivo）
  --port PORT         后端监听端口（默认: 8090，仅绑定 127.0.0.1 由 Nginx 反代）
  --domain DOMAIN     绑定公网域名（如 finance.example.com）
  --email EMAIL       Let's Encrypt 证书通知邮箱
  --enable-https      自动调用 certbot 签发免费 HTTPS 证书
  --swap-mb MB        自动补齐 Swap 大小 MB（默认: 2048）
  --dry-run           仅演练输出全部步骤，不修改系统文件
  -h, --help          显示帮助信息
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --app-dir) APP_DIR="${2:?缺少 --app-dir 参数}"; shift 2 ;;
        --port) APP_PORT="${2:?缺少 --port 参数}"; shift 2 ;;
        --domain) DOMAIN="${2:?缺少 --domain 参数}"; shift 2 ;;
        --email) EMAIL="${2:?缺少 --email 参数}"; shift 2 ;;
        --enable-https) ENABLE_HTTPS=1; shift ;;
        --swap-mb) SWAP_SIZE_MB="${2:?缺少 --swap-mb 参数}"; shift 2 ;;
        --dry-run) DRY_RUN=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) printf '未知参数: %s\n' "$1" >&2; usage >&2; exit 2 ;;
    esac
done

if [[ "${DRY_RUN}" -eq 0 && "$(id -u)" -ne 0 ]]; then
    printf '错误：正式部署需要 root 权限（请使用 sudo bash deploy/install_linux_vps.sh），演练请加 --dry-run\n' >&2
    exit 1
fi

log "开始部署 Nivo V2.1（APP_DIR=${APP_DIR}, PORT=${APP_PORT}, DOMAIN=${DOMAIN:-_}, DRY_RUN=${DRY_RUN}）"

# 1. 检测物理内存并按需创建 2GB Swap（保障 1C1G/2C2G 主机运行离线 PaddleOCR 零 OOM）
ensure_swap() {
    local mem_mb=2048
    if [[ -r /proc/meminfo ]]; then
        mem_mb="$(awk '/MemTotal:/ {printf "%d", $2/1024}' /proc/meminfo)"
    fi
    local has_swap=0
    if [[ -r /proc/swaps ]] && [[ "$(wc -l < /proc/swaps)" -gt 1 ]]; then
        has_swap=1
    fi
    log "检测到物理内存约 ${mem_mb} MB，当前 Swap 状态=${has_swap}"
    if [[ "${mem_mb}" -lt 3584 && "${has_swap}" -eq 0 ]]; then
        log "内存低于 3.5GB 且未开启 Swap，创建 ${SWAP_SIZE_MB}MB /swapfile..."
        run_cmd "fallocate -l ${SWAP_SIZE_MB}M /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=${SWAP_SIZE_MB}"
        run_cmd "chmod 600 /swapfile"
        run_cmd "mkswap /swapfile"
        run_cmd "swapon /swapfile"
        run_cmd "grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab"
        run_cmd "sysctl -w vm.swappiness=20 >/dev/null || true"
        run_cmd "echo 'vm.swappiness=20' > /etc/sysctl.d/99-nivo-swap.conf"
    fi
}

# 2. 安装精简系统依赖（Ubuntu 22.04/24.04 & Debian 12）
install_system_packages() {
    log "安装精简运行依赖（Python3/venv/sqlite3/Nginx/Certbot/OpenCV 轻量共享库）..."
    run_cmd "apt-get update -y"
    run_cmd "DEBIAN_FRONTEND=noninteractive apt-get install -y python3 python3-venv python3-pip sqlite3 nginx certbot python3-certbot-nginx curl rsync ca-certificates libglib2.0-0 libgl1"
}

# 3. 创建非 root 专用系统用户与目录同步
setup_app_files() {
    log "创建专用非 root 账号 ${APP_USER} 并同步代码至 ${APP_DIR}..."
    run_cmd "id -u ${APP_USER} >/dev/null 2>&1 || useradd --system --create-home --home-dir ${APP_DIR} --shell /usr/sbin/nologin ${APP_USER}"
    run_cmd "mkdir -p ${APP_DIR}"
    if [[ "${SRC_DIR}" != "${APP_DIR}" ]]; then
        run_cmd "rsync -a --delete --exclude '.git' --exclude '.venv' --exclude '.pip-packages' --exclude '.ocr-models' --exclude '__pycache__' --exclude '*.db' --exclude '*.db-*' --exclude '.env' --exclude '.nivo_secret' --exclude 'data' --exclude 'backups' '${SRC_DIR}/' '${APP_DIR}/'"
    fi
    run_cmd "mkdir -p ${APP_DIR}/data/portal_uploads ${APP_DIR}/data/knowledge ${APP_DIR}/backups"
    run_cmd "python3 -m venv '${APP_DIR}/.venv'"
    run_cmd "'${APP_DIR}/.venv/bin/pip' install --upgrade pip wheel"
    run_cmd "'${APP_DIR}/.venv/bin/pip' install --no-cache-dir -r '${APP_DIR}/requirements.txt'"
}

# 4. 生成随机 64 位 NIVO_JWT_SECRET 与生产安全环境变量文件 (.env, 600)
setup_env_file() {
    local env_file="${APP_DIR}/.env"
    if [[ "${DRY_RUN}" -eq 1 ]]; then
        log "[DRY-RUN] 检查或生成 ${env_file}（含 64 位随机 NIVO_JWT_SECRET、NIVO_HOST=127.0.0.1、NIVO_PORT=${APP_PORT}、NIVO_ENV=production、NIVO_OCR_THREADS=1）"
        return 0
    fi
    if [[ ! -f "${env_file}" ]]; then
        local jwt_secret init_pwd cookie_sec
        jwt_secret="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
        init_pwd="Nivo@$(python3 -c 'import secrets; print(secrets.token_urlsafe(9))')"
        cookie_sec="false"
        if [[ "${ENABLE_HTTPS}" -eq 1 ]]; then
            cookie_sec="true"
        fi
        cat > "${env_file}" <<EOF
# Nivo V2.1 生产环境变量（权限 600，严禁提交到 Git）
NIVO_ENV=production
PYTHONUTF8=1
NIVO_HOST=127.0.0.1
NIVO_PORT=${APP_PORT}
NIVO_JWT_SECRET=${jwt_secret}
NIVO_INIT_ADMIN_PASSWORD=${init_pwd}
NIVO_COOKIE_SECURE=${cookie_sec}
NIVO_TRUSTED_PROXIES=127.0.0.1,::1
# 公网自助注册开关：open=开放注册 / closed=定向内测拦截公开注册（邀请码激活与短信找回密码仍放行）
NIVO_PUBLIC_REGISTER_MODE=open
NIVO_ALLOW_PUBLIC_SAAS_REGISTER=true
# 公网合规页脚 ICP / 公安备案号（按需取消注释填写，未配置时自动隐藏）
# NIVO_ICP_RECORD=京ICP备2026000001号-1
# NIVO_PSB_RECORD=京公网安备11010502000001号
NIVO_OCR_THREADS=1
NIVO_DB_PATH=${APP_DIR}/finance_v2.db
NIVO_UPLOAD_DIR=${APP_DIR}/data/portal_uploads
NIVO_KB_DIR=${APP_DIR}/data/knowledge
EOF
        chmod 600 "${env_file}"
        log "已生成 ${env_file}；首次管理员初始密码已写入 NIVO_INIT_ADMIN_PASSWORD（登录后请立即修改）。"
    else
        log "检测到已有 ${env_file}，保留既有密钥与配置。"
    fi
    chown -R "${APP_USER}:${APP_USER}" "${APP_DIR}"
}

# 5. 安装 systemd 守护服务（带 1.6GB 内存上限与进程沙箱加固）
install_systemd() {
    local unit_path="/etc/systemd/system/nivo.service"
    log "写入 systemd 服务单元 ${unit_path}..."
    if [[ "${DRY_RUN}" -eq 1 ]]; then
        log "[DRY-RUN] 写入 ${unit_path} 并执行 systemctl daemon-reload && systemctl enable --now nivo"
        return 0
    fi
    cat > "${unit_path}" <<EOF
[Unit]
Description=Nivo V2.1 Smart Finance & Group Cockpit Service
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${APP_USER}
Group=${APP_USER}
WorkingDirectory=${APP_DIR}
EnvironmentFile=${APP_DIR}/.env
ExecStart=${APP_DIR}/.venv/bin/python -B ${APP_DIR}/app.py
Restart=always
RestartSec=3
TimeoutStopSec=20
MemoryHigh=1280M
MemoryMax=1600M
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=${APP_DIR}

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable --now nivo.service
}

# 6. 配置 Nginx 反代（支持 WebSocket、22MB 请求体与边缘阻断敏感文件）与可选 HTTPS
install_nginx() {
    local server_name="${DOMAIN:-_}"
    local conf_path="/etc/nginx/sites-available/nivo"
    log "配置 Nginx 反向代理 ${conf_path}（server_name=${server_name} -> 127.0.0.1:${APP_PORT}）..."
    if [[ "${DRY_RUN}" -eq 1 ]]; then
        log "[DRY-RUN] 写入 ${conf_path}、软链至 sites-enabled、nginx -t && systemctl reload nginx"
        if [[ "${ENABLE_HTTPS}" -eq 1 && -n "${DOMAIN}" ]]; then
            log "[DRY-RUN] 执行 certbot --nginx -d ${DOMAIN} --non-interactive --agree-tos -m ${EMAIL:-admin@${DOMAIN}} --redirect"
        fi
        return 0
    fi
    cat > "${conf_path}" <<EOF
server {
    listen 80;
    listen [::]:80;
    server_name ${server_name};

    client_max_body_size 22m;
    server_tokens off;

    # 边缘硬拦截敏感文件与数据库后缀
    location ~* (^/\.(env|git|nivo_secret)|\.(db|db-wal|db-shm|sqlite|sqlite3|bak)$) {
        return 404;
    }

    # 轻量级健康检查探针（零 NiceGUI 会话开销，供监控与 LB 拨测 /healthz）
    location = /healthz {
        access_log off;
        proxy_pass http://127.0.0.1:${APP_PORT}/healthz;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }

    location / {
        proxy_pass http://127.0.0.1:${APP_PORT};
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_read_timeout 180s;
        proxy_send_timeout 180s;
    }
}
EOF
    ln -sf "${conf_path}" /etc/nginx/sites-enabled/nivo
    rm -f /etc/nginx/sites-enabled/default
    nginx -t
    systemctl reload nginx

    if [[ "${ENABLE_HTTPS}" -eq 1 ]]; then
        if [[ -z "${DOMAIN}" ]]; then
            log "警告：启用 --enable-https 须同时传入 --domain，已跳过 Certbot。"
        else
            local cert_email="${EMAIL:-admin@${DOMAIN}}"
            certbot --nginx -d "${DOMAIN}" --non-interactive --agree-tos -m "${cert_email}" --redirect
        fi
    fi
}

# 7. 配置每日 03:15 定时热备 Cron
install_backup_cron() {
    local cron_file="/etc/cron.d/nivo-backup"
    log "安装每日 03:15 定时热备任务 ${cron_file}..."
    if [[ "${DRY_RUN}" -eq 1 ]]; then
        log "[DRY-RUN] 写入 ${cron_file}（调用 ${APP_DIR}/deploy/backup_to_remote.sh）"
        return 0
    fi
    chmod +x "${APP_DIR}/deploy/backup_to_remote.sh"
    cat > "${cron_file}" <<EOF
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
15 3 * * * ${APP_USER} ${APP_DIR}/deploy/backup_to_remote.sh >> ${APP_DIR}/backups/backup_cron.log 2>&1
EOF
    chmod 644 "${cron_file}"
}

ensure_swap
install_system_packages
setup_app_files
setup_env_file
install_systemd
install_nginx
install_backup_cron

log "部署流程执行完成！自检命令：curl -fsS http://127.0.0.1:${APP_PORT}/healthz && systemctl status nivo --no-pager"
