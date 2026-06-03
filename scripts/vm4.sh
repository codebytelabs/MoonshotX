#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
#  MoonshotX  —  VM4 Remote Control
#  Usage:  ./scripts/vm4.sh <command>
#
#  Commands:
#    status               Show service status + API health
#    start                Start backend + frontend + nginx
#    stop                 Stop backend + frontend
#    restart              Restart backend + frontend + nginx
#    logs                 Tail live backend logs (Ctrl+C to exit)
#    errors               Show last 50 error log lines
#    deploy               Git pull latest code + rebuild frontend + restart
#    ssh                  Open interactive SSH session
#    health               Quick health check (API + endpoints)
#    sync-env             Copy local .env to VM4 and restart backend
#    setup-services       Create systemd services
#    setup-nginx          Configure Nginx
#    migrate-db           Initialize runtime directories
# ─────────────────────────────────────────────────────────────

set -euo pipefail

VM_IP="ec2-3-104-30-177.ap-southeast-2.compute.amazonaws.com"
VM_USER="ubuntu"
SSH_KEY="/Users/vishnuvardhanmedara/AwsCodebyte6Ubuntu-VM4-key.pem"
BOT_DIR="/home/ubuntu/MoonshotX"
SERVICE_BOT="moonshotx-backend.service"
SERVICE_FRONT="moonshotx-frontend.service"
API_PORT="8001"
FRONTEND_PORT="3000"
NGINX_PORT="8889" # Used 8889 to avoid conflict with Moonshot-CEX on 8888

SSH_CMD="ssh -i $SSH_KEY -o StrictHostKeyChecking=no $VM_USER@$VM_IP"

# ── Helpers ──────────────────────────────────────────────────

red()    { printf "\033[0;31m%s\033[0m\n" "$*"; }
green()  { printf "\033[0;32m%s\033[0m\n" "$*"; }
cyan()   { printf "\033[0;36m%s\033[0m\n" "$*"; }
bold()   { printf "\033[1m%s\033[0m\n" "$*"; }

remote() {
  $SSH_CMD "$@"
}

# ── Commands ─────────────────────────────────────────────────

cmd_status() {
  bold "═══ MoonshotX VM4 Status ═══"
  $SSH_CMD 'bash -s' <<REMOTE_EOF
echo "── Services ──"
printf "  Backend:  "; systemctl is-active $SERVICE_BOT 2>/dev/null || echo "not found"
printf "  Frontend: "; systemctl is-active $SERVICE_FRONT 2>/dev/null || echo "not found"
printf "  Nginx:    "; systemctl is-active nginx 2>/dev/null || echo "not found"
printf "  MongoDB:  "
if sudo docker ps --filter name=moonshot-mongo --format '{{.Status}}' 2>/dev/null | grep -q '^Up'; then
  echo "active (docker)"
elif systemctl is-active mongod >/dev/null 2>&1; then
  echo "active (systemd)"
else
  echo "down"
fi

echo ""
echo "── Ports ──"
ss -tlnp 2>/dev/null | grep -E ':(${API_PORT}|${FRONTEND_PORT}|${NGINX_PORT}) ' | awk '{print "  " \$4}' || echo "  (none)"

echo ""
echo "── Backend ──"
python3 -c '
import json, urllib.request
try:
    r = urllib.request.urlopen("http://localhost:${API_PORT}/api/system/status", timeout=5)
    d = json.loads(r.read())
    print("  Status: " + d.get("status", "unknown"))
    print("  Regime: " + d.get("regime", "unknown"))
except Exception as ex:
    print("  API not responding: " + str(ex))
'

echo ""
echo "── Last 3 log lines ──"
tail -3 /tmp/moonshotx_backend.log 2>/dev/null || tail -3 ${BOT_DIR}/logs/backend.log 2>/dev/null || echo "  No logs"
REMOTE_EOF
}

cmd_start() {
  bold "Starting MoonshotX on VM4..."
  remote "
    sudo systemctl start $SERVICE_BOT
    sudo systemctl start $SERVICE_FRONT
    sudo systemctl start nginx
    sleep 3
    printf 'Backend:  '; systemctl is-active $SERVICE_BOT
    printf 'Frontend: '; systemctl is-active $SERVICE_FRONT
    printf 'Nginx:    '; systemctl is-active nginx
  "
  green "✅ Started"
}

cmd_stop() {
  bold "Stopping MoonshotX on VM4..."
  remote "
    sudo systemctl stop $SERVICE_BOT
    sudo systemctl stop $SERVICE_FRONT
    printf 'Backend:  '; systemctl is-active $SERVICE_BOT || true
    printf 'Frontend: '; systemctl is-active $SERVICE_FRONT || true
  "
  green "✅ Stopped (nginx still running)"
}

cmd_restart() {
  bold "Restarting MoonshotX on VM4..."
  remote "
    sudo systemctl restart $SERVICE_BOT
    sudo systemctl restart $SERVICE_FRONT
    sudo systemctl restart nginx
    sleep 5
    printf 'Backend:  '; systemctl is-active $SERVICE_BOT
    printf 'Frontend: '; systemctl is-active $SERVICE_FRONT
    printf 'Nginx:    '; systemctl is-active nginx
  "
  green "✅ Restarted"
}

cmd_logs() {
  bold "Tailing backend logs (Ctrl+C to exit)..."
  $SSH_CMD "tail -f /tmp/moonshotx_backend.log"
}

cmd_errors() {
  bold "Last 50 backend log lines:"
  remote "tail -50 /tmp/moonshotx_backend.log 2>/dev/null || echo 'No log'"
}

cmd_deploy() {
  bold "Deploying latest code to VM4..."

  cyan "1/4  Syncing code via rsync..."
  SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
  REPO_ROOT="$(dirname "$SCRIPT_DIR")"
  rsync -avz --exclude '.git' --exclude 'node_modules' --exclude 'venv' --exclude 'backend/venv' --exclude '.env' --exclude '__pycache__' -e "ssh -i $SSH_KEY -o StrictHostKeyChecking=no" "$REPO_ROOT/" "$VM_USER@$VM_IP:$BOT_DIR/"

  cyan "2/4  Install Python deps..."
  remote "cd $BOT_DIR/backend && python3 -m venv venv && source venv/bin/activate && pip install -r requirements.txt -q 2>&1 | tail -5"

  cyan "3/4  Build frontend..."
  remote "cd $BOT_DIR/frontend && npm install --legacy-peer-deps 2>&1 | tail -3 && npm run build 2>&1 | tail -10"

  cyan "4/4  Restart services..."
  remote "
    sudo systemctl daemon-reload
    sudo systemctl restart $SERVICE_BOT
    sudo systemctl restart $SERVICE_FRONT
    sudo systemctl restart nginx
    sleep 6
    printf 'Backend:  '; systemctl is-active $SERVICE_BOT
    printf 'Frontend: '; systemctl is-active $SERVICE_FRONT
    printf 'Nginx:    '; systemctl is-active nginx
  "
  green "✅ Deployed and restarted"
  cmd_health
}

cmd_ssh() {
  bold "Opening SSH to VM4..."
  $SSH_CMD
}

cmd_health() {
  $SSH_CMD 'bash -s' <<REMOTE_EOF
python3 -c '
import json, urllib.request
base = "http://localhost:${API_PORT}"
checks = [
    ("/api/system/status",      "System Status"),
    ("/api/regime",             "Regime Check"),
    ("/api/account",            "Alpaca Account"),
]
for path, label in checks:
    try:
        r = urllib.request.urlopen(base + path, timeout=5)
        d = json.loads(r.read())
        print(label + ": OK | HTTP " + str(r.status))
    except Exception as ex:
        print(label + ": FAIL | " + str(ex))
'
REMOTE_EOF
}

cmd_sync_env() {
  bold "Syncing local .env to VM4..."
  SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
  REPO_ROOT="$(dirname "$SCRIPT_DIR")"
  scp -i "$SSH_KEY" -o StrictHostKeyChecking=no "$REPO_ROOT/backend/.env" "$VM_USER@$VM_IP:$BOT_DIR/backend/.env" || scp -i "$SSH_KEY" -o StrictHostKeyChecking=no "$REPO_ROOT/.env" "$VM_USER@$VM_IP:$BOT_DIR/backend/.env"
  remote "chown ubuntu:ubuntu $BOT_DIR/backend/.env && chmod 600 $BOT_DIR/backend/.env"
  green "✅ .env synced"
  cyan "Restarting bot with new config..."
  remote "sudo systemctl restart $SERVICE_BOT && sleep 5 && printf 'Backend: '; systemctl is-active $SERVICE_BOT"
  green "✅ Backend restarted with updated .env"
}

cmd_migrate_db() {
  bold "Initializing runtime directories on VM4..."
  remote "
    mkdir -p $BOT_DIR
    cd $BOT_DIR
    mkdir -p logs
    echo 'Runtime directories created.'
  "
  green "✅ Directories initialized"
}

cmd_setup_services() {
  bold "Writing systemd service files on VM4..."
  $SSH_CMD 'sudo bash -s' <<REMOTE_EOF
# moonshotx-backend.service
cat > /etc/systemd/system/moonshotx-backend.service << 'EOF'
[Unit]
Description=MoonshotX Backend
After=network.target mongod.service

[Service]
Type=simple
User=ubuntu
WorkingDirectory=${BOT_DIR}/backend
EnvironmentFile=${BOT_DIR}/backend/.env
ExecStart=${BOT_DIR}/backend/venv/bin/python -m uvicorn server:app --host 0.0.0.0 --port ${API_PORT} --workers 1
Restart=always
RestartSec=10
StandardOutput=append:/tmp/moonshotx_backend.log
StandardError=append:/tmp/moonshotx_backend.log

[Install]
WantedBy=multi-user.target
EOF

# moonshotx-frontend.service
cat > /etc/systemd/system/moonshotx-frontend.service << 'EOF'
[Unit]
Description=MoonshotX Frontend
After=network.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=${BOT_DIR}/frontend
Environment=NODE_ENV=production
Environment=PORT=${FRONTEND_PORT}
ExecStart=/usr/bin/npx serve -s build -l ${FRONTEND_PORT}
Restart=always
RestartSec=10
StandardOutput=append:/tmp/moonshotx_frontend.log
StandardError=append:/tmp/moonshotx_frontend.log

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
echo "Service files written. Run './scripts/vm4.sh start' to launch."
REMOTE_EOF
  green "✅ Systemd services configured on VM4"
}

cmd_setup_nginx() {
  bold "Configuring nginx on VM4..."
  $SSH_CMD 'sudo bash -s' <<REMOTE_EOF
cat > /etc/nginx/sites-available/moonshotx << 'EOF'
server {
    listen ${NGINX_PORT};

    location / {
        proxy_pass http://127.0.0.1:${FRONTEND_PORT};
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection 'upgrade';
        proxy_set_header Host \$host;
        proxy_cache_bypass \$http_upgrade;
    }

    location /api/ {
        proxy_pass http://127.0.0.1:${API_PORT};
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
    }

    location /ws {
        proxy_pass http://127.0.0.1:${API_PORT}/ws;
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection 'upgrade';
        proxy_set_header Host \$host;
    }
}
EOF

ln -sf /etc/nginx/sites-available/moonshotx /etc/nginx/sites-enabled/moonshotx
nginx -t && sudo systemctl restart nginx
echo "Nginx configured and restarted."
REMOTE_EOF
  green "✅ Nginx configured on VM4"
}

# ── Main ─────────────────────────────────────────────────────

case "${1:-}" in
  status)          cmd_status ;;
  start)           cmd_start ;;
  stop)            cmd_stop ;;
  restart)         cmd_restart ;;
  logs)            cmd_logs ;;
  errors)          cmd_errors ;;
  deploy)          cmd_deploy ;;
  ssh)             cmd_ssh ;;
  health)          cmd_health ;;
  "sync-env")      cmd_sync_env ;;
  migrate-db)      cmd_migrate_db ;;
  setup-services)  cmd_setup_services ;;
  setup-nginx)     cmd_setup_nginx ;;
  *)
    bold "MoonshotX VM4 Remote Control"
    echo ""
    echo "VM4: ${VM_IP} | User: ${VM_USER} | Dir: ${BOT_DIR}"
    echo ""
    echo "Usage: $0 <command>"
    echo ""
    echo "Core:"
    echo "  status          Show service status"
    echo "  start           Start backend + frontend + nginx"
    echo "  stop            Stop backend + frontend"
    echo "  restart         Restart all services"
    echo "  logs            Tail live backend logs (Ctrl+C to exit)"
    echo "  errors          Show last 50 error log lines"
    echo "  deploy          Git pull + install deps + rebuild + restart"
    echo "  health          Quick health check (API + endpoints)"
    echo "  ssh             Open interactive SSH session to VM4"
    echo "  sync-env        Copy local .env to VM4 + restart backend"
    echo ""
    echo "Setup (run once on a fresh deployment):"
    echo "  setup-services       Write moonshotx-backend and moonshotx-frontend systemd units"
    echo "  setup-nginx          Configure nginx reverse proxy"
    echo "  migrate-db           Initialize runtime directories"
    ;;
esac
