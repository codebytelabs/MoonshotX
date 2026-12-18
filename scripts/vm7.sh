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
  local stamp
  stamp="$(date -u +%Y-%m-%d)"
  local dest_dir="${LOCAL_BACKUP_ROOT}/${stamp}"
  mkdir -p "${dest_dir}"

  bold "Creating & pulling VM7 daily disaster-recovery backup -> ${dest_dir}"
  remote "${BOT_DIR}/scripts/vm7_backup_snapshot.sh"

  local attempt=1
  local max_attempts=3
  until rsync -avz --partial -e "ssh ${SSH_OPTS} -o ServerAliveInterval=15 -o ServerAliveCountMax=3" \
    "${VM_USER}@${VM_HOST}:${BOT_DIR}/backups/latest/" \
    "${dest_dir}/"; do
    if [ "${attempt}" -ge "${max_attempts}" ]; then
      red "Backup rsync failed after ${max_attempts} attempts"
      return 1
    fi
    attempt=$((attempt + 1))
    yellow "Transient rsync failure — retrying (${attempt}/${max_attempts})..."
    sleep 3
  done

  ln -sfn "${dest_dir}" "${LOCAL_BACKUP_ROOT}/latest"

  # Prune local backups older than 30 days
  find "${LOCAL_BACKUP_ROOT}" -maxdepth 1 -type d -name '20*' -mtime +30 -exec rm -rf {} + 2>/dev/null || true

  green "✅ Backup complete: ${dest_dir}"
  ls -lh "${dest_dir}"
}

cmd_restore_backup() {
  local src_dir="${1:-${LOCAL_BACKUP_ROOT}/latest}"
  if [ ! -d "${src_dir}" ]; then
    red "Backup directory not found: ${src_dir}"
    exit 1
  fi
  bold "Restoring backup from ${src_dir} -> VM7 (${VM_HOST})..."
  remote "systemctl stop ${SERVICE_BOT} || true"
  rsync -avz -e "ssh ${SSH_OPTS}" "${src_dir}/data/" "${VM_USER}@${VM_HOST}:${BOT_DIR}/data/"
  rsync -avz -e "ssh ${SSH_OPTS}" "${src_dir}/config/" "${VM_USER}@${VM_HOST}:${BOT_DIR}/config/"
  [ -f "${src_dir}/PERFORMANCE_LOG.md" ] && scp ${SSH_OPTS} "${src_dir}/PERFORMANCE_LOG.md" "${VM_USER}@${VM_HOST}:${BOT_DIR}/PERFORMANCE_LOG.md"
  if [ -f "${src_dir}/${MONGO_DB}.archive.gz" ]; then
    scp ${SSH_OPTS} "${src_dir}/${MONGO_DB}.archive.gz" "${VM_USER}@${VM_HOST}:/tmp/${MONGO_DB}.archive.gz"
    remote "docker exec -i ${MONGO_CONTAINER} mongorestore --drop --gzip --archive < /tmp/${MONGO_DB}.archive.gz && rm -f /tmp/${MONGO_DB}.archive.gz"
  fi
  remote "systemctl start ${SERVICE_BOT}"
  green "✅ Restore complete and backend restarted"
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
  pull-backup)    cmd_pull_backup ;;
  restore-backup) cmd_restore_backup "${2:-}" ;;
  ssh)            cmd_ssh ;;
  *)
    bold "MoonshotX-Pulse v2.0 VM7 Control"
    echo "Usage: $0 {status|start|stop|restart|logs|errors|deploy|health|pull-backup|restore-backup|ssh}"
    ;;
esac
