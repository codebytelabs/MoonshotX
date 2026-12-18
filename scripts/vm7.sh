#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  MoonshotX-Pulse v2.0  —  VM7 Remote Control & Daily Disaster-Recovery Backup
#  Usage:  ./scripts/vm7.sh <command>
#
#  Commands:
#    status            Show services, MongoDB, ports, and API status
#    start             Start backend + nginx + mongo
#    stop              Stop backend
#    restart           Restart backend + nginx
#    logs              Tail live backend logs
#    errors            Show last 80 backend log lines
#    deploy            Rsync code + update venv + rebuild frontend + restart
#    health            Verify API endpoints, Alpaca account, TimeMachine & UI
#    pull-backup       Run remote Mongo + data/memory snapshot & rsync to local Mac
#    restore-backup    Restore latest local backup archive back to VM7
#    ssh               Open interactive SSH session to VM7
# ─────────────────────────────────────────────────────────────────────────────

set -euo pipefail

VM_HOST="${VM7_HOST:-93.93.205.184}"
VM_USER="${VM7_USER:-root}"
SSH_KEY="${VM7_SSH_KEY:-/Users/vishnuvardhanmedara/ssh-key-2026-01-31.key}"
BOT_DIR="/opt/moonshotx"
SERVICE_BOT="moonshotx-pulse-backend.service"
API_PORT="8001"
NGINX_PORT="8889"
MONGO_CONTAINER="moonshot-mongo"
MONGO_DB="moonshotx_pulse"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(dirname "$SCRIPT_DIR")"
LOCAL_BACKUP_ROOT="${REPO_ROOT}/backups/vm7"

SSH_OPTS="-i ${SSH_KEY} -o StrictHostKeyChecking=no -o ConnectTimeout=12"
SSH_CMD="ssh ${SSH_OPTS} ${VM_USER}@${VM_HOST}"

red()    { printf "\033[0;31m%s\033[0m\n" "$*"; }
green()  { printf "\033[0;32m%s\033[0m\n" "$*"; }
cyan()   { printf "\033[0;36m%s\033[0m\n" "$*"; }
bold()   { printf "\033[1m%s\033[0m\n" "$*"; }

remote() {
  ${SSH_CMD} "$@"
}

cmd_status() {
  bold "═══ MoonshotX-Pulse VM7 (${VM_HOST}) Status ═══"
  ${SSH_CMD} 'bash -s' <<REMOTE_EOF
echo "── Services ──"
printf "  Backend:  "; systemctl is-active ${SERVICE_BOT} 2>/dev/null || echo "not found"
printf "  Nginx:    "; systemctl is-active nginx 2>/dev/null || echo "not found"
printf "  Backup:   "; systemctl is-active moonshotx-backup.timer 2>/dev/null || echo "not found"
printf "  MongoDB:  "; docker ps --filter name=${MONGO_CONTAINER} --format '{{.Status}}' 2>/dev/null || echo "down"

echo ""
echo "── Ports ──"
ss -tlnp 2>/dev/null | grep -E ':(80|${API_PORT}|${NGINX_PORT}|27017) ' | awk '{print "  " \$4}' || true

echo ""
echo "── API Quick Check ──"
curl -s --max-time 5 http://127.0.0.1:${API_PORT}/api/system/status | python3 -m json.tool 2>/dev/null || echo "  API not responding"
REMOTE_EOF
}

cmd_start() {
  bold "Starting MoonshotX-Pulse on VM7..."
  remote "
    docker start ${MONGO_CONTAINER} >/dev/null 2>&1 || true
    systemctl start ${SERVICE_BOT}
    systemctl start nginx
    sleep 3
    printf 'Backend: '; systemctl is-active ${SERVICE_BOT}
    printf 'Nginx:   '; systemctl is-active nginx
  "
  green "✅ Started"
}

cmd_stop() {
  bold "Stopping MoonshotX-Pulse backend on VM7..."
  remote "systemctl stop ${SERVICE_BOT} && systemctl is-active ${SERVICE_BOT} || true"
  green "✅ Stopped"
}

cmd_restart() {
  bold "Restarting MoonshotX-Pulse on VM7..."
  remote "
    systemctl restart ${SERVICE_BOT}
    systemctl restart nginx
    sleep 4
    printf 'Backend: '; systemctl is-active ${SERVICE_BOT}
    printf 'Nginx:   '; systemctl is-active nginx
  "
  green "✅ Restarted"
}

cmd_logs() {
  bold "Tailing VM7 backend logs (Ctrl+C to exit)..."
  ${SSH_CMD} "journalctl -u ${SERVICE_BOT} -f -n 100"
}

cmd_errors() {
  bold "Last 80 backend log lines on VM7:"
  remote "journalctl -u ${SERVICE_BOT} -n 80 --no-pager"
}

cmd_deploy() {
  bold "Deploying MoonshotX-Pulse v2.0 to VM7 (${VM_HOST})..."

  cyan "1/4  Syncing code via rsync..."
  rsync -avz --delete \
    --exclude '.git' \
    --exclude 'node_modules' \
    --exclude 'frontend/node_modules' \
    --exclude 'frontend/build' \
    --exclude 'venv' \
    --exclude 'backend/venv' \
    --exclude '.env' \
    --exclude '.env.*' \
    --exclude 'MoonshotX-Forex/.env' \
    --exclude 'frontend/.env*' \
    --exclude '__pycache__' \
    --exclude 'backups' \
    --exclude 'mongo-data' \
    --exclude 'logs' \
    --exclude 'data/agent_runs/*' \
    --exclude 'data/memory/*' \
    --exclude 'data/sessions.db*' \
    --exclude 'config/chiron_promotions.json' \
    -e "ssh ${SSH_OPTS}" \
    "${REPO_ROOT}/" "${VM_USER}@${VM_HOST}:${BOT_DIR}/"

  cyan "2/4  Updating Python 3.14 virtualenv..."
  remote "cd ${BOT_DIR}/backend && ([ -d venv ] || python3 -m venv venv) && ./venv/bin/pip install -r requirements.txt -q"

  cyan "3/4  Building React cockpit frontend (same-origin /api & /ws)..."
  remote "
    printf 'REACT_APP_BACKEND_URL=\n' > ${BOT_DIR}/frontend/.env.production
    cd ${BOT_DIR}/frontend
    npm install --legacy-peer-deps --silent 2>&1 | tail -5
    npm run build 2>&1 | tail -12
  "

  cyan "4/4  Restarting backend & nginx..."
  remote "
    systemctl daemon-reload
    systemctl restart ${SERVICE_BOT}
    systemctl restart nginx
    sleep 5
    printf 'Backend: '; systemctl is-active ${SERVICE_BOT}
    printf 'Nginx:   '; systemctl is-active nginx
  "
  green "✅ Deployed to VM7"
  cmd_health
}

cmd_health() {
  bold "Checking VM7 API & UI health..."
  ${SSH_CMD} 'bash -s' <<REMOTE_EOF
python3 - << 'PY'
import json, urllib.request
for url, label in [
    ("http://127.0.0.1:${API_PORT}/api/", "Root"),
    ("http://127.0.0.1:${API_PORT}/api/system/status", "System Status"),
    ("http://127.0.0.1:${API_PORT}/api/account", "Alpaca Account"),
    ("http://127.0.0.1:${API_PORT}/api/regime", "Hybrid Regime"),
    ("http://127.0.0.1:${API_PORT}/api/pulse/timemachine/SPY", "TimeMachine SPY"),
    ("http://127.0.0.1:${NGINX_PORT}/", "Nginx UI (:8889)"),
]:
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            body = r.read().decode("utf-8", errors="ignore")
            preview = body[:140].replace("\n", " ")
            print(f"  OK  [{r.status}] {label}: {preview}")
    except Exception as e:
        print(f"  FAIL {label}: {e}")
PY
REMOTE_EOF
}

cmd_pull_backup() {
  local mode="${1:-full}"
  local pull_only="${2:-}"
  if [[ "${mode}" != "full" && "${mode}" != "diff" ]]; then
    red "Usage: $0 pull-backup [full|diff] [--pull-only]"
    exit 1
  fi

  local full_root="${LOCAL_BACKUP_ROOT}/full"
  local diff_root="${LOCAL_BACKUP_ROOT}/diff"
  mkdir -p "${full_root}" "${diff_root}"

  if [[ "${pull_only}" != "--pull-only" ]]; then
    bold "Running VM7 ${mode} DR backup (pulse + forex + hedgefund)..."
    remote "${BOT_DIR}/scripts/vm7_dr_backup.sh ${mode}"
  fi

  # Sync AES-256 decryption key to MacBook (chmod 600) if present on VM7
  if remote "[ -f /root/.moonshotx-backup.pass ]" 2>/dev/null; then
    scp -q ${SSH_OPTS} "${VM_USER}@${VM_HOST}:/root/.moonshotx-backup.pass" "${HOME}/.moonshotx-backup.pass"
    chmod 600 "${HOME}/.moonshotx-backup.pass"
  fi

  local remote_link="${BOT_DIR}/backups/dr/latest_${mode}"
  local snap_name
  snap_name="$(remote "basename \"\$(readlink -f '${remote_link}')\"")"
  if [[ -z "${snap_name}" || "${snap_name}" == "latest_${mode}" ]]; then
    red "No remote ${mode} snapshot found on VM7"
    return 1
  fi

  local dest_dir link_args=()
  if [[ "${mode}" == "full" ]]; then
    dest_dir="${full_root}/${snap_name}"
  else
    dest_dir="${diff_root}/${snap_name}"
    if [[ -d "${LOCAL_BACKUP_ROOT}/latest_full" ]]; then
      link_args=(--link-dest="$(cd "${LOCAL_BACKUP_ROOT}/latest_full" && pwd)")
    fi
  fi
  local stage_dir="${dest_dir}.staging.$$"
  mkdir -p "${stage_dir}"

  bold "Pulling VM7 ${mode} backup (${snap_name}) -> ${dest_dir}"
  local attempt=1
  local max_attempts=3
  until rsync -avz --partial "${link_args[@]}" -e "ssh ${SSH_OPTS} -o ServerAliveInterval=15 -o ServerAliveCountMax=3" \
    "${VM_USER}@${VM_HOST}:${remote_link}/" \
    "${stage_dir}/"; do
    if [ "${attempt}" -ge "${max_attempts}" ]; then
      rm -rf "${stage_dir}"
      red "Backup rsync failed after ${max_attempts} attempts"
      return 1
    fi
    attempt=$((attempt + 1))
    yellow "Transient rsync failure — retrying (${attempt}/${max_attempts})..."
    sleep 3
  done

  # Verify integrity of all 3 MongoDB archives locally BEFORE promoting or pruning old backups
  for arch in \
    "${stage_dir}/pulse/moonshotx_pulse.archive.gz" \
    "${stage_dir}/forex/moonshotx_forex.archive.gz" \
    "${stage_dir}/hedgefund/moonshotx_hedgefund.archive.gz"; do
    if [[ ! -s "${arch}" ]] || ! gzip -t "${arch}"; then
      rm -rf "${stage_dir}"
      red "Local integrity check FAILED for ${arch} — old backups preserved!"
      return 1
    fi
  done

  rm -rf "${dest_dir}"
  mv "${stage_dir}" "${dest_dir}"

  if [[ "${mode}" == "full" ]]; then
    ln -sfn "${dest_dir}" "${LOCAL_BACKUP_ROOT}/latest_full"
    ln -sfn "${dest_dir}" "${LOCAL_BACKUP_ROOT}/latest"
    # Safe Verify-Then-Delete: prune old fulls, legacy flat date dirs, and superseded diffs
    for old in "${full_root}"/*; do
      if [[ -d "${old}" && "$(basename "${old}")" != "${snap_name}" ]]; then
        rm -rf "${old}"
      fi
    done
    rm -rf "${diff_root}"/*
    find "${LOCAL_BACKUP_ROOT}" -maxdepth 1 -type d -name '20*' -exec rm -rf {} + 2>/dev/null || true
  else
    ln -sfn "${dest_dir}" "${LOCAL_BACKUP_ROOT}/latest_diff"
    ln -sfn "${dest_dir}" "${LOCAL_BACKUP_ROOT}/latest"
    local today_prefix="${snap_name%%_*}"
    for old in "${diff_root}"/*; do
      if [[ -d "${old}" && "$(basename "${old}")" != "${today_prefix}"* ]]; then
        rm -rf "${old}"
      fi
    done
  fi

  green "✅ Local ${mode} backup verified & complete: ${dest_dir}"
  du -sh "${dest_dir}" "${dest_dir}"/* 2>/dev/null || true
}

cmd_restore_backup() {
  local src_dir="${1:-${LOCAL_BACKUP_ROOT}/latest_full}"
  local project="${2:-all}"
  if [[ "${src_dir}" == "full" ]]; then
    src_dir="${LOCAL_BACKUP_ROOT}/latest_full"
  elif [[ "${src_dir}" == "diff" ]]; then
    src_dir="${LOCAL_BACKUP_ROOT}/latest_diff"
  fi
  if [[ ! -d "${src_dir}" ]]; then
    red "Backup directory not found: ${src_dir}"
    exit 1
  fi
  bold "Restoring (${project}) from ${src_dir} -> VM7 (${VM_HOST})..."

  restore_one_db() {
    local arch="$1"
    local db_name="$2"
    if [[ -f "${arch}" ]]; then
      scp -q ${SSH_OPTS} "${arch}" "${VM_USER}@${VM_HOST}:/tmp/${db_name}.archive.gz"
      remote "docker exec -i ${MONGO_CONTAINER} mongorestore --drop --gzip --archive --nsInclude='${db_name}.*' < /tmp/${db_name}.archive.gz && rm -f /tmp/${db_name}.archive.gz"
    fi
  }

  if [[ "${project}" == "all" || "${project}" == "pulse" ]] && [[ -d "${src_dir}/pulse" ]]; then
    cyan "Restoring pulse..."
    remote "systemctl stop ${SERVICE_BOT} || true"
    [[ -d "${src_dir}/pulse/data" ]] && rsync -az -e "ssh ${SSH_OPTS}" "${src_dir}/pulse/data/" "${VM_USER}@${VM_HOST}:${BOT_DIR}/data/"
    [[ -f "${src_dir}/pulse/sessions.db" ]] && scp -q ${SSH_OPTS} "${src_dir}/pulse/sessions.db" "${VM_USER}@${VM_HOST}:${BOT_DIR}/data/sessions.db"
    [[ -d "${src_dir}/pulse/config" ]] && rsync -az -e "ssh ${SSH_OPTS}" "${src_dir}/pulse/config/" "${VM_USER}@${VM_HOST}:${BOT_DIR}/config/"
    [[ -f "${src_dir}/pulse/PERFORMANCE_LOG.md" ]] && scp -q ${SSH_OPTS} "${src_dir}/pulse/PERFORMANCE_LOG.md" "${VM_USER}@${VM_HOST}:${BOT_DIR}/PERFORMANCE_LOG.md"
    [[ -f "${src_dir}/pulse/dot.env.backup" ]] && scp -q ${SSH_OPTS} "${src_dir}/pulse/dot.env.backup" "${VM_USER}@${VM_HOST}:${BOT_DIR}/.env" && remote "chmod 600 ${BOT_DIR}/.env"
    restore_one_db "${src_dir}/pulse/moonshotx_pulse.archive.gz" "moonshotx_pulse"
    remote "systemctl start ${SERVICE_BOT}"
  fi

  if [[ "${project}" == "all" || "${project}" == "forex" ]] && [[ -d "${src_dir}/forex" ]]; then
    cyan "Restoring forex..."
    remote "systemctl stop moonshotx-forex.service || true"
    [[ -d "${src_dir}/forex/data" ]] && rsync -az -e "ssh ${SSH_OPTS}" "${src_dir}/forex/data/" "${VM_USER}@${VM_HOST}:${BOT_DIR}/MoonshotX-Forex/data/"
    [[ -f "${src_dir}/forex/dot.env.backup" ]] && scp -q ${SSH_OPTS} "${src_dir}/forex/dot.env.backup" "${VM_USER}@${VM_HOST}:${BOT_DIR}/MoonshotX-Forex/.env" && remote "chmod 600 ${BOT_DIR}/MoonshotX-Forex/.env"
    restore_one_db "${src_dir}/forex/moonshotx_forex.archive.gz" "moonshotx_forex"
    remote "systemctl start moonshotx-forex.service"
  fi

  if [[ "${project}" == "all" || "${project}" == "hedgefund" ]] && [[ -d "${src_dir}/hedgefund" ]]; then
    cyan "Restoring hedgefund..."
    remote "systemctl stop moonshotx-hedgefund-api.service || true"
    [[ -d "${src_dir}/hedgefund/data" ]] && rsync -az -e "ssh ${SSH_OPTS}" "${src_dir}/hedgefund/data/" "${VM_USER}@${VM_HOST}:/opt/moonshotx-hedgefund/data/"
    [[ -f "${src_dir}/hedgefund/sessions.db" ]] && scp -q ${SSH_OPTS} "${src_dir}/hedgefund/sessions.db" "${VM_USER}@${VM_HOST}:/opt/moonshotx-hedgefund/data/sessions.db"
    [[ -d "${src_dir}/hedgefund/config" ]] && rsync -az -e "ssh ${SSH_OPTS}" "${src_dir}/hedgefund/config/" "${VM_USER}@${VM_HOST}:/opt/moonshotx-hedgefund/config/"
    [[ -f "${src_dir}/hedgefund/dot.env.backup" ]] && scp -q ${SSH_OPTS} "${src_dir}/hedgefund/dot.env.backup" "${VM_USER}@${VM_HOST}:/opt/moonshotx-hedgefund/.env" && remote "chmod 600 /opt/moonshotx-hedgefund/.env"
    restore_one_db "${src_dir}/hedgefund/moonshotx_hedgefund.archive.gz" "moonshotx_hedgefund"
    remote "systemctl start moonshotx-hedgefund-api.service"
  fi

  green "✅ Restore (${project}) complete and services restarted"
}

cmd_gdrive_setup() {
  if ! command -v rclone >/dev/null 2>&1; then
    red "rclone not installed locally. Run: brew install rclone"
    exit 1
  fi
  bold "1/3  Authorizing Google Drive (opens browser once on your Mac)..."
  if ! rclone listremotes 2>/dev/null | grep -qx "gdrive:"; then
    rclone config create gdrive drive scope drive
  else
    yellow "Local rclone remote 'gdrive:' already exists — reusing it."
  fi

  bold "2/3  Copying rclone Google Drive config & AES-256 backup key to VM7..."
  local conf_path
  conf_path="$(rclone config file | tail -n 1)"
  remote "mkdir -p /root/.config/rclone && chmod 700 /root/.config/rclone"
  scp -q ${SSH_OPTS} "${conf_path}" "${VM_USER}@${VM_HOST}:/root/.config/rclone/rclone.conf"
  remote "chmod 600 /root/.config/rclone/rclone.conf"
  remote "if [ ! -s /root/.moonshotx-backup.pass ]; then openssl rand -base64 32 > /root/.moonshotx-backup.pass && chmod 600 /root/.moonshotx-backup.pass; fi"
  scp -q ${SSH_OPTS} "${VM_USER}@${VM_HOST}:/root/.moonshotx-backup.pass" "${HOME}/.moonshotx-backup.pass"
  chmod 600 "${HOME}/.moonshotx-backup.pass"

  bold "3/3  Testing live encrypted full backup -> Google Drive (gdrive:MoonshotX-VM7-Backups)..."
  remote "${BOT_DIR}/scripts/vm7_dr_backup.sh full"
  remote "rclone lsf -R gdrive:MoonshotX-VM7-Backups/"
  green "✅ Google Drive 24/7 autonomous backup active! (Works even when your MacBook is OFF)"
}

cmd_ssh() {
  ${SSH_CMD}
}

case "${1:-}" in
  status)         cmd_status ;;
  start)          cmd_start ;;
  stop)           cmd_stop ;;
  restart)        cmd_restart ;;
  logs)           cmd_logs ;;
  errors)         cmd_errors ;;
  deploy)         cmd_deploy ;;
  health)         cmd_health ;;
  pull-backup)    cmd_pull_backup "${2:-full}" "${3:-}" ;;
  restore-backup) cmd_restore_backup "${2:-}" "${3:-all}" ;;
  gdrive-setup)   cmd_gdrive_setup ;;
  ssh)            cmd_ssh ;;
  *)
    bold "MoonshotX Suite VM7 Control & DR"
    echo "Usage: $0 {status|start|stop|restart|logs|errors|deploy|health|pull-backup [full|diff]|restore-backup [path] [all|pulse|forex|hedgefund]|gdrive-setup|ssh}"
    ;;
esac
