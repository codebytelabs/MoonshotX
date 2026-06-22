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
printf "  Backend (Alpaca): "; systemctl is-active moonshotx-backend.service 2>/dev/null || echo "not found"
printf "  Backend (Moomoo): "; systemctl is-active moonshotx-backend-moomoo.service 2>/dev/null || echo "not found"
printf "  Frontend:         "; systemctl is-active moonshotx-frontend.service 2>/dev/null || echo "not found"
printf "  Nginx:            "; systemctl is-active nginx 2>/dev/null || echo "not found"

echo ""
echo "── Ports ──"
ss -tlnp 2>/dev/null | grep -E ':(8001|8002|3000|8889|8890|11111) ' | awk '{print "  " \$4}' || echo "  (none)"
REMOTE_EOF
}

cmd_start() {
  bold "Starting MoonshotX on VM4..."
  remote "
    sudo systemctl start moonshotx-backend.service
    sudo systemctl start moonshotx-backend-moomoo.service
    sudo systemctl start moonshotx-frontend.service
    sudo systemctl start nginx
    sleep 3
    printf 'Backend (Alpaca): '; systemctl is-active moonshotx-backend.service
    printf 'Backend (Moomoo): '; systemctl is-active moonshotx-backend-moomoo.service
    printf 'Frontend:         '; systemctl is-active moonshotx-frontend.service
    printf 'Nginx:            '; systemctl is-active nginx
  "
  green "✅ Started"
}

cmd_stop() {
  bold "Stopping MoonshotX on VM4..."
  remote "
    sudo systemctl stop moonshotx-backend.service
    sudo systemctl stop moonshotx-backend-moomoo.service
    sudo systemctl stop moonshotx-frontend.service
  "
  green "✅ Stopped (nginx still running)"
}

cmd_restart() {
  bold "Restarting MoonshotX on VM4..."
  remote "
    sudo systemctl restart moonshotx-backend.service
    sudo systemctl restart moonshotx-backend-moomoo.service
    sudo systemctl restart moonshotx-frontend.service
    sudo systemctl restart nginx
  "
  green "✅ Restarted"
}

cmd_logs() {
  bold "Tailing backend logs (Ctrl+C to exit)..."
  $SSH_CMD "tail -f /tmp/moonshotx_backend.log /tmp/moonshotx_backend_moomoo.log"
}

cmd_errors() {
  bold "Last 50 backend log lines:"
  remote "tail -50 /tmp/moonshotx_backend.log /tmp/moonshotx_backend_moomoo.log 2>/dev/null || echo 'No log'"
}

cmd_deploy() {
  bold "Deploying latest code to VM4..."

  cyan "1/4  Syncing code via rsync..."
  SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
  REPO_ROOT="$(dirname "$SCRIPT_DIR")"
  rsync -avz --exclude '.git' --exclude 'node_modules' --exclude 'venv' --exclude 'backend/venv' --exclude '.env' --exclude '.env.moomoo' --exclude '__pycache__' --exclude 'PERFORMANCE_LOG.md' -e "ssh -i $SSH_KEY -o StrictHostKeyChecking=no" "$REPO_ROOT/" "$VM_USER@$VM_IP:$BOT_DIR/"

  cyan "2/4  Install Python deps..."
  remote "cd $BOT_DIR/backend && python3 -m venv venv && source venv/bin/activate && pip install -r requirements.txt -q 2>&1 | tail -5"

  cyan "3/4  Build frontend..."
  remote "cd $BOT_DIR/frontend && npm install --legacy-peer-deps 2>&1 | tail -3 && npm run build 2>&1 | tail -10"

  cyan "4/4  Restart services..."
  remote "
    sudo systemctl daemon-reload
    sudo systemctl restart moonshotx-backend.service
    sudo systemctl restart moonshotx-backend-moomoo.service
    sudo systemctl restart moonshotx-frontend.service
    sudo systemctl restart nginx
  "
  green "✅ Deployed and restarted"
}

cmd_ssh() {
  bold "Opening SSH to VM4..."
  $SSH_CMD
}

cmd_sync_env() {
  bold "Syncing local env configs to VM4..."
  SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
  REPO_ROOT="$(dirname "$SCRIPT_DIR")"
  
  # Copy .env
  if [ -f "$REPO_ROOT/backend/.env" ]; then
    scp -i "$SSH_KEY" -o StrictHostKeyChecking=no "$REPO_ROOT/backend/.env" "$VM_USER@$VM_IP:$BOT_DIR/backend/.env"
  elif [ -f "$REPO_ROOT/.env" ]; then
    scp -i "$SSH_KEY" -o StrictHostKeyChecking=no "$REPO_ROOT/.env" "$VM_USER@$VM_IP:$BOT_DIR/backend/.env"
  fi
  
  # Ensure .env.moomoo exists on remote by copying .env and injecting Moomoo overrides
  remote "
    cp $BOT_DIR/backend/.env $BOT_DIR/backend/.env.moomoo
    sed -i '/BROKER/d' $BOT_DIR/backend/.env.moomoo
    sed -i '/DB_NAME/d' $BOT_DIR/backend/.env.moomoo
    echo 'BROKER=moomoo' >> $BOT_DIR/backend/.env.moomoo
    echo 'DB_NAME=moonshotx_moomoo' >> $BOT_DIR/backend/.env.moomoo
    echo 'MOOMOO_HOST=127.0.0.1' >> $BOT_DIR/backend/.env.moomoo
    echo 'MOOMOO_PORT=11111' >> $BOT_DIR/backend/.env.moomoo
    chown ubuntu:ubuntu $BOT_DIR/backend/.env* && chmod 600 $BOT_DIR/backend/.env*
  "
  green "✅ Environments synced and Moomoo overrides applied"
}

cmd_setup_services() {
  bold "Writing systemd service files on VM4..."
  $SSH_CMD 'sudo bash -s' <<REMOTE_EOF
# moonshotx-backend.service (Alpaca)
cat > /etc/systemd/system/moonshotx-backend.service << 'EOF'
[Unit]
Description=MoonshotX Backend (Alpaca)
After=network.target mongod.service

[Service]
Type=simple
User=ubuntu
WorkingDirectory=${BOT_DIR}/backend
EnvironmentFile=${BOT_DIR}/backend/.env
ExecStart=${BOT_DIR}/backend/venv/bin/python -m uvicorn server:app --host 0.0.0.0 --port 8001 --workers 1
Restart=always
RestartSec=10
StandardOutput=append:/tmp/moonshotx_backend.log
StandardError=append:/tmp/moonshotx_backend.log

[Install]
WantedBy=multi-user.target
EOF

# moonshotx-backend-moomoo.service (Moomoo)
cat > /etc/systemd/system/moonshotx-backend-moomoo.service << 'EOF'
[Unit]
Description=MoonshotX Backend (Moomoo)
After=network.target mongod.service

[Service]
Type=simple
User=ubuntu
WorkingDirectory=${BOT_DIR}/backend
EnvironmentFile=${BOT_DIR}/backend/.env.moomoo
ExecStart=${BOT_DIR}/backend/venv/bin/python -m uvicorn server:app --host 0.0.0.0 --port 8002 --workers 1
Restart=always
RestartSec=10
StandardOutput=append:/tmp/moonshotx_backend_moomoo.log
StandardError=append:/tmp/moonshotx_backend_moomoo.log

[Install]
WantedBy=multi-user.target
EOF

# moonshotx-frontend.service (Shared UI on port 3000)
cat > /etc/systemd/system/moonshotx-frontend.service << 'EOF'
[Unit]
Description=MoonshotX Frontend
After=network.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=${BOT_DIR}/frontend
Environment=NODE_ENV=production
Environment=PORT=3000
ExecStart=/usr/bin/npx serve -s build -l 3000
Restart=always
RestartSec=10
StandardOutput=append:/tmp/moonshotx_frontend.log
StandardError=append:/tmp/moonshotx_frontend.log

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
echo "Service files written."
REMOTE_EOF
  green "✅ Systemd services configured on VM4"
}

cmd_setup_nginx() {
  bold "Configuring dual nginx proxy on VM4..."
  $SSH_CMD 'sudo bash -s' <<REMOTE_EOF
cat > /etc/nginx/sites-available/moonshotx << 'EOF'
# ALpaca Instance
server {
    listen 8889;

    location / {
        proxy_pass http://127.0.0.1:3000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection 'upgrade';
        proxy_set_header Host \$host;
        proxy_cache_bypass \$http_upgrade;
    }

    location /api/ {
        proxy_pass http://127.0.0.1:8001;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
    }

    location /ws {
        proxy_pass http://127.0.0.1:8001/ws;
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection 'upgrade';
        proxy_set_header Host \$host;
    }
}

# Moomoo Instance
server {
    listen 8890;

    location / {
        proxy_pass http://127.0.0.1:3000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection 'upgrade';
        proxy_set_header Host \$host;
        proxy_cache_bypass \$http_upgrade;
    }

    location /api/ {
        proxy_pass http://127.0.0.1:8002;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
    }

    location /ws {
        proxy_pass http://127.0.0.1:8002/ws;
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
  green "✅ Nginx dual-proxy configured on VM4"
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
  "sync-env")      cmd_sync_env ;;
  setup-services)  cmd_setup_services ;;
  setup-nginx)     cmd_setup_nginx ;;
  *)
    bold "MoonshotX VM4 Remote Control"
    echo ""
    echo "Usage: $0 <command>"
    ;;
esac

