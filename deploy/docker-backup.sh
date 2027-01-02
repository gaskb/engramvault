#!/usr/bin/env bash
set -euo pipefail

# Scheduled Docker-native online backup for EngramVault (#83).
# Runs SQLite VACUUM INTO inside the running container and reminds about off-host master key backup.
#
# Usage:
#   ./deploy/docker-backup.sh [container_name] [keep_snapshots]
#
# Example cron entry (nightly at 03:15):
#   15 3 * * * /dati/docker/engramvault/docker-backup.sh engramvault 14 >> /var/log/engramvault-backup.log 2>&1

CONTAINER_NAME="${1:-engramvault}"
KEEP_SNAPSHOTS="${2:-14}"
DB_PATH_IN_CONTAINER="${ENGRAMVAULT_DB_PATH:-/app/data/vault.db}"

echo "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] Starting EngramVault online backup (container=${CONTAINER_NAME}, keep=${KEEP_SNAPSHOTS})"
docker exec "${CONTAINER_NAME}" \
  python -m engramvault.cli.main backup --db "${DB_PATH_IN_CONTAINER}" --keep "${KEEP_SNAPSHOTS}"

echo "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] Reminder: store .engramvault.key (or ENGRAMVAULT_MASTER_KEY) separately from SQLite snapshots."
