#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# MoonshotX Unified VM7 Disaster-Recovery Backup Engine
# Covers all 3 live projects in organized subfolders:
#   - pulse/      (MoonshotX-Pulse: moonshotx_pulse DB, sessions.db, memory, traces, Chiron, .env, journal)
#   - forex/      (MoonshotX-Forex: moonshotx_forex DB, data, .env, journal)
#   - hedgefund/  (MoonshotX-HedgeFund: moonshotx_hedgefund DB, sessions.db, memory, traces, .env, api.log)
#   - infra/      (systemd unit files + nginx site configs — full mode)
#
# Modes:
#   vm7_dr_backup.sh full   -> Daily full backup, integrity-verified; deletes old full & old diffs ONLY AFTER success
#   vm7_dr_backup.sh diff   -> Market-hours 2h differential (changed files since last full + fresh atomic DB dumps)
#
# Google Drive Push (works 24/7 even when MacBook is OFF):
#   If rclone remote "gdrive" is configured, packs each project subfolder into an AES-256
#   GPG-encrypted .tar.gz.gpg archive and uploads to gdrive:MoonshotX-VM7-Backups/{full,diff}/...
#   Verifies remote upload BEFORE pruning old remote full & old remote diffs.
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

MODE="${1:-full}"
if [[ "${MODE}" != "full" && "${MODE}" != "diff" ]]; then
  echo "Usage: $0 [full|diff]" >&2
  exit 1
fi

PULSE_DIR="${PULSE_DIR:-/opt/moonshotx}"
FOREX_DIR="${FOREX_DIR:-/opt/moonshotx/MoonshotX-Forex}"
HF_DIR="${HF_DIR:-/opt/moonshotx-hedgefund}"
MONGO_CONTAINER="${MONGO_CONTAINER:-moonshot-mongo}"

DR_ROOT="${DR_ROOT:-/opt/moonshotx/backups/dr}"
FULL_ROOT="${DR_ROOT}/full"
DIFF_ROOT="${DR_ROOT}/diff"
MARKER_FILE="${DR_ROOT}/.last_full_marker"
PASS_FILE="${BACKUP_PASS_FILE:-/root/.moonshotx-backup.pass}"
GDRIVE_REMOTE="${GDRIVE_REMOTE:-gdrive:MoonshotX-VM7-Backups}"

DAY_UTC="$(date -u +%Y-%m-%d)"
STAMP_UTC="$(date -u +%Y-%m-%d_%H%MZ)"
TS_ISO="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

mkdir -p "${FULL_ROOT}" "${DIFF_ROOT}"
chmod 700 "${DR_ROOT}" "${FULL_ROOT}" "${DIFF_ROOT}"

# Auto-promote diff -> full if no verified base full exists yet
if [[ "${MODE}" == "diff" && ( ! -L "${DR_ROOT}/latest_full" || ! -f "${MARKER_FILE}" ) ]]; then
  echo "[vm7_dr_backup] No base full backup found — promoting diff to full"
  MODE="full"
fi

if [[ "${MODE}" == "full" ]]; then
  SNAP_NAME="${DAY_UTC}"
  DEST="${FULL_ROOT}/${SNAP_NAME}"
  STAGE="${FULL_ROOT}/.${SNAP_NAME}.staging.$$"
else
  SNAP_NAME="${STAMP_UTC}"
  DEST="${DIFF_ROOT}/${SNAP_NAME}"
  STAGE="${DIFF_ROOT}/.${SNAP_NAME}.staging.$$"
fi

trap 'rm -rf "${STAGE}" "${STAGE}.enc"' EXIT
mkdir -p "${STAGE}/pulse" "${STAGE}/forex" "${STAGE}/hedgefund"
if [[ "${MODE}" == "full" ]]; then
  mkdir -p "${STAGE}/infra"
fi

# ── Helpers ───────────────────────────────────────────────────────────────────

dump_mongo_db() {
  local db_name="$1"
  local out_file="$2"
  if docker ps --filter "name=${MONGO_CONTAINER}" --format '{{.Names}}' | grep -qx "${MONGO_CONTAINER}"; then
    docker exec "${MONGO_CONTAINER}" mongodump --quiet --db "${db_name}" --gzip --archive > "${out_file}"
  else
    echo "[vm7_dr_backup] ERROR: MongoDB container ${MONGO_CONTAINER} not running!" >&2
    return 1
  fi
}

backup_sqlite() {
  local src="$1"
  local dst="$2"
  if [[ ! -f "${src}" ]]; then
    return 0
  fi
  if [[ "${MODE}" == "diff" && -f "${MARKER_FILE}" && ! "${src}" -nt "${MARKER_FILE}" ]]; then
    return 0
  fi
  mkdir -p "$(dirname "${dst}")"
  if command -v sqlite3 >/dev/null 2>&1; then
    sqlite3 "${src}" ".backup '${dst}'"
  else
    cp -a "${src}" "${dst}"
  fi
}

copy_dir_tree() {
  local src_dir="$1"
  local dst_dir="$2"
  if [[ ! -d "${src_dir}" ]]; then
    return 0
  fi
  mkdir -p "${dst_dir}"
  if [[ "${MODE}" == "full" ]]; then
    rsync -a --exclude '*.db-wal' --exclude '*.db-shm' --exclude 'sessions.db' "${src_dir}/" "${dst_dir}/"
  else
    # Differential: copy ONLY files modified since last full marker
    (
      cd "${src_dir}"
      find . -type f -newer "${MARKER_FILE}" ! -name 'sessions.db*' -print0 \
        | rsync -a --from0 --files-from=- ./ "${dst_dir}/" 2>/dev/null || true
    )
  fi
}

copy_file_if_changed() {
  local src="$1"
  local dst="$2"
  local perm="${3:-}"
  if [[ ! -f "${src}" ]]; then
    return 0
  fi
  if [[ "${MODE}" == "diff" && -f "${MARKER_FILE}" && ! "${src}" -nt "${MARKER_FILE}" ]]; then
    return 0
  fi
  mkdir -p "$(dirname "${dst}")"
  cp -a "${src}" "${dst}"
  if [[ -n "${perm}" ]]; then
    chmod "${perm}" "${dst}"
  fi
}

# ── 1. PULSE (MoonshotX-Pulse Intraday) ───────────────────────────────────────
dump_mongo_db "moonshotx_pulse" "${STAGE}/pulse/moonshotx_pulse.archive.gz"
backup_sqlite "${PULSE_DIR}/data/sessions.db" "${STAGE}/pulse/sessions.db"
copy_dir_tree "${PULSE_DIR}/data" "${STAGE}/pulse/data"
copy_dir_tree "${PULSE_DIR}/backend/data" "${STAGE}/pulse/backend_data"
copy_dir_tree "${PULSE_DIR}/config" "${STAGE}/pulse/config"
copy_file_if_changed "${PULSE_DIR}/PERFORMANCE_LOG.md" "${STAGE}/pulse/PERFORMANCE_LOG.md"
copy_file_if_changed "${PULSE_DIR}/.env" "${STAGE}/pulse/dot.env.backup" "600"
if [[ "${MODE}" == "full" ]]; then
  journalctl -u moonshotx-pulse-backend -n 3000 --no-pager > "${STAGE}/pulse/pulse-journal.log" 2>/dev/null || true
else
  journalctl -u moonshotx-pulse-backend --since "2 hours ago" --no-pager > "${STAGE}/pulse/pulse-journal.log" 2>/dev/null || true
fi

# ── 2. FOREX (MoonshotX-Forex Tokyo Fix Lab) ──────────────────────────────────
dump_mongo_db "moonshotx_forex" "${STAGE}/forex/moonshotx_forex.archive.gz"
copy_dir_tree "${FOREX_DIR}/data" "${STAGE}/forex/data"
copy_dir_tree "${FOREX_DIR}/backend/data" "${STAGE}/forex/backend_data"
copy_file_if_changed "${FOREX_DIR}/.env" "${STAGE}/forex/dot.env.backup" "600"
if [[ "${MODE}" == "full" ]]; then
  journalctl -u moonshotx-forex -n 3000 --no-pager > "${STAGE}/forex/forex-journal.log" 2>/dev/null || true
else
  journalctl -u moonshotx-forex --since "2 hours ago" --no-pager > "${STAGE}/forex/forex-journal.log" 2>/dev/null || true
fi

# ── 3. HEDGEFUND (MoonshotX-HedgeFund) ────────────────────────────────────────
dump_mongo_db "moonshotx_hedgefund" "${STAGE}/hedgefund/moonshotx_hedgefund.archive.gz"
backup_sqlite "${HF_DIR}/data/sessions.db" "${STAGE}/hedgefund/sessions.db"
copy_dir_tree "${HF_DIR}/data" "${STAGE}/hedgefund/data"
copy_dir_tree "${HF_DIR}/backend/data" "${STAGE}/hedgefund/backend_data"
copy_dir_tree "${HF_DIR}/config" "${STAGE}/hedgefund/config"
copy_file_if_changed "${HF_DIR}/PERFORMANCE_LOG.md" "${STAGE}/hedgefund/PERFORMANCE_LOG.md"
copy_file_if_changed "${HF_DIR}/.env" "${STAGE}/hedgefund/dot.env.backup" "600"
if [[ -f /var/log/moonshotx-hedgefund-api.log ]]; then
  if [[ "${MODE}" == "full" ]]; then
    tail -n 5000 /var/log/moonshotx-hedgefund-api.log > "${STAGE}/hedgefund/api.log" 2>/dev/null || true
  else
    tail -n 1000 /var/log/moonshotx-hedgefund-api.log > "${STAGE}/hedgefund/api.log" 2>/dev/null || true
  fi
fi

# ── 4. INFRA (Systemd + Nginx configs in Full mode) ───────────────────────────
if [[ "${MODE}" == "full" ]]; then
  cp -a /etc/systemd/system/moonshotx-*.service /etc/systemd/system/moonshotx-*.timer "${STAGE}/infra/" 2>/dev/null || true
  cp -a /etc/nginx/sites-available/moonshotx-* "${STAGE}/infra/" 2>/dev/null || true
fi

# ── 5. Integrity Verification BEFORE Commit / Prune ───────────────────────────
for arch in \
  "${STAGE}/pulse/moonshotx_pulse.archive.gz" \
  "${STAGE}/forex/moonshotx_forex.archive.gz" \
  "${STAGE}/hedgefund/moonshotx_hedgefund.archive.gz"; do
  if [[ ! -s "${arch}" ]] || ! gzip -t "${arch}"; then
    echo "[vm7_dr_backup] ERROR: Integrity check failed for ${arch}" >&2
    exit 1
  fi
done

if [[ "${MODE}" == "full" ]]; then
  for envf in "${STAGE}/pulse/dot.env.backup" "${STAGE}/hedgefund/dot.env.backup"; do
    if [[ ! -s "${envf}" ]]; then
      echo "[vm7_dr_backup] ERROR: Missing critical env backup ${envf}" >&2
      exit 1
    fi
  done
fi

BASE_FULL_NAME="$(basename "$(readlink -f "${DR_ROOT}/latest_full" 2>/dev/null || echo "${DAY_UTC}")")"
if [[ "${MODE}" == "full" ]]; then
  BASE_FULL_NAME="${SNAP_NAME}"
fi

python3 - "${STAGE}" "${MODE}" "${SNAP_NAME}" "${TS_ISO}" "${BASE_FULL_NAME}" <<'PY'
import hashlib, json, os, sys
from pathlib import Path

stage, mode, snap_name, ts_iso, base_full = sys.argv[1:6]
root = Path(stage)
checksums = {}
for rel in [
    "pulse/moonshotx_pulse.archive.gz",
    "forex/moonshotx_forex.archive.gz",
    "hedgefund/moonshotx_hedgefund.archive.gz",
]:
    p = root / rel
    if p.exists():
        h = hashlib.sha256(p.read_bytes()).hexdigest()
        checksums[rel] = {"bytes": p.stat().st_size, "sha256": h}

projects = {}
for proj in ("pulse", "forex", "hedgefund", "infra"):
    d = root / proj
    if d.exists():
        files = [f for f in d.rglob("*") if f.is_file()]
        projects[proj] = {"file_count": len(files), "bytes": sum(f.stat().st_size for f in files)}

manifest = {
    "schema_version": 2,
    "mode": mode,
    "snapshot": snap_name,
    "base_full": base_full,
    "created_at_utc": ts_iso,
    "host": os.uname().nodename,
    "projects": projects,
    "mongo_archives": checksums,
}
(root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
PY

# Atomic promotion of staged directory
rm -rf "${DEST}"
mv "${STAGE}" "${DEST}"
chmod 700 "${DEST}"

if [[ "${MODE}" == "full" ]]; then
  ln -sfn "${DEST}" "${DR_ROOT}/latest_full"
  ln -sfn "${DEST}" "${DR_ROOT}/latest"
  touch "${MARKER_FILE}"
  # Maintain backward-compatible symlink for legacy scripts
  ln -sfn "${DEST}/pulse" "${PULSE_DIR}/backups/latest"
else
  ln -sfn "${DEST}" "${DR_ROOT}/latest_diff"
  ln -sfn "${DEST}" "${DR_ROOT}/latest"
fi

# ── 6. Push Encrypted Archives to Google Drive (Autonomous 24/7) ──────────────
GDRIVE_SYNCED="skipped"
if command -v rclone >/dev/null 2>&1 && rclone listremotes 2>/dev/null | grep -qx "gdrive:"; then
  if [[ ! -s "${PASS_FILE}" ]]; then
    openssl rand -base64 32 > "${PASS_FILE}"
    chmod 600 "${PASS_FILE}"
  fi

  ENC_DIR="${STAGE}.enc"
  mkdir -p "${ENC_DIR}"
  cp "${DEST}/manifest.json" "${ENC_DIR}/manifest.json"

  EXPECTED_FILES=("manifest.json")
  for sub in pulse forex hedgefund infra; do
    if [[ -d "${DEST}/${sub}" ]]; then
      tar -czf - -C "${DEST}" "${sub}" \
        | gpg --batch --yes --symmetric --cipher-algo AES256 --passphrase-file "${PASS_FILE}" \
          -o "${ENC_DIR}/${sub}.tar.gz.gpg"
      EXPECTED_FILES+=("${sub}.tar.gz.gpg")
    fi
  done

  REMOTE_SUB="${GDRIVE_REMOTE}/${MODE}/${SNAP_NAME}"
  echo "[vm7_dr_backup] Uploading ${MODE} encrypted archives -> ${REMOTE_SUB}"
  rclone copy "${ENC_DIR}/" "${REMOTE_SUB}/" --transfers 4 --retries 3 --low-level-retries 5

  # Verify remote upload BEFORE pruning old Google Drive backups
  REMOTE_LIST="$(rclone lsf "${REMOTE_SUB}/")"
  ALL_OK=true
  for ef in "${EXPECTED_FILES[@]}"; do
    if ! echo "${REMOTE_LIST}" | grep -qx "${ef}"; then
      ALL_OK=false
      echo "[vm7_dr_backup] ERROR: Remote verification missing ${ef} in ${REMOTE_SUB}" >&2
    fi
  done

  if [[ "${ALL_OK}" == "true" ]]; then
    GDRIVE_SYNCED="ok"
    if [[ "${MODE}" == "full" ]]; then
      # Delete old remote full backups ONLY AFTER new full is verified
      for old_full in $(rclone lsf --dirs-only "${GDRIVE_REMOTE}/full/" 2>/dev/null | sed 's:/$::'); do
        if [[ -n "${old_full}" && "${old_full}" != "${SNAP_NAME}" ]]; then
          echo "[vm7_dr_backup] Pruning old GDrive full: ${old_full}"
          rclone purge "${GDRIVE_REMOTE}/full/${old_full}" || true
        fi
      done
      # Delete old remote differentials superseded by the new full
      for old_diff in $(rclone lsf --dirs-only "${GDRIVE_REMOTE}/diff/" 2>/dev/null | sed 's:/$::'); do
        if [[ -n "${old_diff}" ]]; then
          echo "[vm7_dr_backup] Pruning superseded GDrive diff: ${old_diff}"
          rclone purge "${GDRIVE_REMOTE}/diff/${old_diff}" || true
        fi
      done
    else
      # Prune any remote diffs not belonging to today's base full day
      for old_diff in $(rclone lsf --dirs-only "${GDRIVE_REMOTE}/diff/" 2>/dev/null | sed 's:/$::'); do
        if [[ -n "${old_diff}" && "${old_diff}" != "${DAY_UTC}"* ]]; then
          rclone purge "${GDRIVE_REMOTE}/diff/${old_diff}" || true
        fi
      done
    fi
  else
    echo "[vm7_dr_backup] WARNING: GDrive upload incomplete — old remote backups preserved!" >&2
    GDRIVE_SYNCED="failed"
  fi
  rm -rf "${ENC_DIR}"
fi

# ── 7. Safe Verify-Then-Prune on VM7 Local Disk ───────────────────────────────
if [[ "${MODE}" == "full" ]]; then
  # Delete older fulls on VM7 only after new verified full is in place
  for old_dir in "${FULL_ROOT}"/*; do
    [[ -d "${old_dir}" ]] || continue
    if [[ "$(basename "${old_dir}")" != "${SNAP_NAME}" ]]; then
      rm -rf "${old_dir}"
    fi
  done
  # Delete superseded diffs on VM7
  rm -rf "${DIFF_ROOT}"/*
else
  # Keep only today's diffs on VM7
  for old_dir in "${DIFF_ROOT}"/*; do
    [[ -d "${old_dir}" ]] || continue
    if [[ "$(basename "${old_dir}")" != "${DAY_UTC}"* ]]; then
      rm -rf "${old_dir}"
    fi
  done
fi

echo "[vm7_dr_backup] SUCCESS mode=${MODE} snap=${SNAP_NAME} size=$(du -sh "${DEST}" | cut -f1) gdrive=${GDRIVE_SYNCED}"
