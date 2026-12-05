#!/usr/bin/env bash
# ==============================================================================
# Nivo V2.1 — 每日自动热备与异地同步脚本（SQLite .backup / PostgreSQL pg_dump）
# 特性：
#   1. 零锁表在线热备（SQLite 使用原生 .backup，PostgreSQL 使用 pg_dump）
#   2. gzip -9 压缩 + SHA-256 校验文件留存
#   3. 可选异地同步至 Cloudflare R2 (10GB 免费) / 阿里云 OSS / AWS S3（rclone 或 aws cli）
#   4. 本地自动保留最近 14 天热备，滚动清理过期备份
# 用法：
#   bash deploy/backup_to_remote.sh
#   bash deploy/backup_to_remote.sh --dry-run
# ==============================================================================
set -euo pipefail

APP_DIR="${NIVO_APP_DIR:-/opt/nivo}"
BACKUP_DIR="${NIVO_BACKUP_DIR:-${APP_DIR}/backups/daily}"
RETENTION_DAYS="${NIVO_BACKUP_RETENTION_DAYS:-14}"
DRY_RUN=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --app-dir) APP_DIR="${2:?缺少 --app-dir}"; shift 2 ;;
        --backup-dir) BACKUP_DIR="${2:?缺少 --backup-dir}"; shift 2 ;;
        --retention-days) RETENTION_DAYS="${2:?缺少 --retention-days}"; shift 2 ;;
        --dry-run) DRY_RUN=1; shift ;;
        *) printf '未知参数: %s\n' "$1" >&2; exit 2 ;;
    esac
done

if [[ -f "${APP_DIR}/.env" ]]; then
    set -a
    # shellcheck disable=SC1091
    source "${APP_DIR}/.env"
    set +a
fi

STAMP="$(date +%Y%m%d_%H%M%S)"
DB_PATH="${NIVO_DB_PATH:-${APP_DIR}/finance_v2.db}"
DB_URL="${DATABASE_URL:-}"
RCLONE_REMOTE="${NIVO_BACKUP_RCLONE_REMOTE:-}"
S3_BUCKET="${NIVO_BACKUP_S3_BUCKET:-}"
S3_ENDPOINT="${NIVO_BACKUP_S3_ENDPOINT:-}"

log() {
    printf '[NIVO-BACKUP %s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"
}

if [[ "${DRY_RUN}" -eq 1 ]]; then
    log "[DRY-RUN] APP_DIR=${APP_DIR} BACKUP_DIR=${BACKUP_DIR} RETENTION_DAYS=${RETENTION_DAYS}"
    if [[ "${DB_URL}" == postgresql* ]]; then
        log "[DRY-RUN] 将执行 pg_dump 热备 -> ${BACKUP_DIR}/nivo_pg_${STAMP}.dump.gz"
    else
        log "[DRY-RUN] 将执行 sqlite3 '${DB_PATH}' .backup -> ${BACKUP_DIR}/nivo_sqlite_${STAMP}.db.gz"
    fi
    log "[DRY-RUN] 远端配置：RCLONE_REMOTE=${RCLONE_REMOTE:-未配置} S3_BUCKET=${S3_BUCKET:-未配置}"
    exit 0
fi

mkdir -p "${BACKUP_DIR}"
ARCHIVE_FILE=""

if [[ "${DB_URL}" == postgresql* ]]; then
    PG_CONN="${DB_URL/postgresql+asyncpg:\/\//postgresql:\/\/}"
    RAW_FILE="${BACKUP_DIR}/nivo_pg_${STAMP}.dump"
    log "正在执行 PostgreSQL 在线热备..."
    pg_dump --format=custom --file="${RAW_FILE}" "${PG_CONN}"
    gzip -9 "${RAW_FILE}"
    ARCHIVE_FILE="${RAW_FILE}.gz"
else
    if [[ ! -f "${DB_PATH}" ]]; then
        log "错误：未找到 SQLite 数据库文件 ${DB_PATH}"
        exit 1
    fi
    RAW_FILE="${BACKUP_DIR}/nivo_sqlite_${STAMP}.db"
    log "正在执行 SQLite 在线 .backup 热备（零锁表）..."
    sqlite3 "${DB_PATH}" ".timeout 10000" ".backup '${RAW_FILE}'"
    gzip -9 "${RAW_FILE}"
    ARCHIVE_FILE="${RAW_FILE}.gz"
fi

sha256sum "${ARCHIVE_FILE}" > "${ARCHIVE_FILE}.sha256"
log "本地热备完成：${ARCHIVE_FILE} ($(du -h "${ARCHIVE_FILE}" | awk '{print $1}'))"

# 可选异地同步（优先 rclone，支持 Cloudflare R2 免费 10GB；其次 aws cli）
if [[ -n "${RCLONE_REMOTE}" ]]; then
    if command -v rclone >/dev/null 2>&1; then
        log "正在通过 rclone 异地同步至 ${RCLONE_REMOTE}..."
        rclone copy "${ARCHIVE_FILE}" "${RCLONE_REMOTE}"
        rclone copy "${ARCHIVE_FILE}.sha256" "${RCLONE_REMOTE}"
        log "rclone 异地同步完成。"
    else
        log "警告：已配置 NIVO_BACKUP_RCLONE_REMOTE 但系统未安装 rclone，已跳过异地上传。"
    fi
elif [[ -n "${S3_BUCKET}" ]]; then
    if command -v aws >/dev/null 2>&1; then
        EXTRA_ARGS=()
        if [[ -n "${S3_ENDPOINT}" ]]; then
            EXTRA_ARGS+=(--endpoint-url "${S3_ENDPOINT}")
        fi
        log "正在通过 S3/R2 异地同步至 s3://${S3_BUCKET}/nivo-backups/..."
        aws s3 cp "${ARCHIVE_FILE}" "s3://${S3_BUCKET}/nivo-backups/$(basename "${ARCHIVE_FILE}")" "${EXTRA_ARGS[@]}"
        aws s3 cp "${ARCHIVE_FILE}.sha256" "s3://${S3_BUCKET}/nivo-backups/$(basename "${ARCHIVE_FILE}.sha256")" "${EXTRA_ARGS[@]}"
        log "S3/R2 异地同步完成。"
    else
        log "警告：已配置 NIVO_BACKUP_S3_BUCKET 但系统未安装 aws cli，已跳过异地上传。"
    fi
fi

# 滚动清理超过 RETENTION_DAYS 天的本地热备文件
find "${BACKUP_DIR}" -type f \( -name 'nivo_*.gz' -o -name 'nivo_*.sha256' \) -mtime "+${RETENTION_DAYS}" -delete
log "已完成超过 ${RETENTION_DAYS} 天历史本地热备清理。"
