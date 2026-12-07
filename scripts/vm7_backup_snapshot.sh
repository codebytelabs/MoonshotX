#!/usr/bin/env bash
# Runs ON VM7 to create an atomic, consistent snapshot of all MoonshotX-Pulse state:
#   - MongoDB dump (moonshotx_pulse: trades, positions, bayesian_priors, cooldowns, agent_logs, nav_snapshots, regime_history, self_improvement_reviews)
#   - SQLite FTS5 sessions.db (via sqlite3 .backup for hot consistency)
#   - Persistent JSONL memory (data/memory/) & agent traces (data/agent_runs/)
#   - Chiron parameter promotions (config/chiron_promotions.json) & PERFORMANCE_LOG.md
#   - .env (chmod 600 inside backup dir)

set -euo pipefail

BOT_DIR="${BOT_DIR:-/opt/moonshotx}"
MONGO_CONTAINER="${MONGO_CONTAINER:-moonshot-mongo}"
MONGO_DB="${MONGO_DB:-moonshotx_pulse}"
STAMP="$(date -u +%Y-%m-%d_%H%M%SZ)"
DEST="${BOT_DIR}/backups/snapshots/${STAMP}"

mkdir -p "${DEST}/data" "${DEST}/config"

# 1. MongoDB compressed archive
if docker ps --filter "name=${MONGO_CONTAINER}" --format '{{.Names}}' | grep -q "^${MONGO_CONTAINER}\$"; then
  docker exec "${MONGO_CONTAINER}" mongodump --db "${MONGO_DB}" --gzip --archive > "${DEST}/${MONGO_DB}.archive.gz"
fi

# 2. Hot SQLite backup of sessions.db (avoids WAL lock corruption)
if [ -f "${BOT_DIR}/data/sessions.db" ]; then
  if command -v sqlite3 >/dev/null 2>&1; then
    sqlite3 "${BOT_DIR}/data/sessions.db" ".backup '${DEST}/data/sessions.db'"
  else
    cp -a "${BOT_DIR}/data/sessions.db"* "${DEST}/data/"
  fi
fi

# 3. Persistent memory, agent run logs, backend data
[ -d "${BOT_DIR}/data/memory" ] && cp -a "${BOT_DIR}/data/memory" "${DEST}/data/"
[ -d "${BOT_DIR}/data/agent_runs" ] && cp -a "${BOT_DIR}/data/agent_runs" "${DEST}/data/"
[ -d "${BOT_DIR}/backend/data" ] && mkdir -p "${DEST}/backend_data" && cp -a "${BOT_DIR}/backend/data/." "${DEST}/backend_data/"

# 4. Chiron promotions, performance log, and encrypted/restricted env
[ -d "${BOT_DIR}/config" ] && cp -a "${BOT_DIR}/config/." "${DEST}/config/"
[ -f "${BOT_DIR}/PERFORMANCE_LOG.md" ] && cp -a "${BOT_DIR}/PERFORMANCE_LOG.md" "${DEST}/PERFORMANCE_LOG.md"
if [ -f "${BOT_DIR}/.env" ]; then
  cp -a "${BOT_DIR}/.env" "${DEST}/dot.env.backup"
  chmod 600 "${DEST}/dot.env.backup"
fi

chmod 700 "${BOT_DIR}/backups" "${DEST}"
ln -sfn "${DEST}" "${BOT_DIR}/backups/latest"

# Prune remote snapshots older than 14 days
find "${BOT_DIR}/backups/snapshots" -mindepth 1 -maxdepth 1 -type d -mtime +14 -exec rm -rf {} + 2>/dev/null || true

echo "[vm7_backup_snapshot] Snapshot created: ${DEST}"
du -sh "${DEST}"
