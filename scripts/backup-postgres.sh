#!/usr/bin/env bash
# Nightly pg_dump of the OverFast postgres database.
#
# player_snapshots and hero_stats_snapshots are history Blizzard cannot hand
# back; player_profiles and static_data only cost refetch time. This gives a
# fast recovery from the one failure mode the volume fix does not cover:
# somebody drops the volume (`docker compose down -v` is a single flag away) or
# the filesystem corrupts it. Refilling 654 profiles and 576 static rows from
# Blizzard happens lazily and behind the throttle, so a restore is minutes
# instead of days of slow cold starts.
#
# With /etc/overfast-backup.env in place each dump is also uploaded to an S3
# bucket, so the history tables survive the loss of the server. Without that file
# the dumps stay local. Setup and restore from the bucket: scripts/vps/README.md.
#
# Install (as root on the VPS):
#   0 4 * * * /opt/overfast-api/scripts/backup-postgres.sh >>/var/log/overfast-backup.log 2>&1
#
# Restore (verified end to end: tables truncated, then restored intact):
#   docker compose -f /opt/overfast-api/docker-compose.yml exec -T postgres \
#       sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
#              --clean --if-exists --no-owner' \
#       < /var/backups/overfast/overfast-<stamp>.dump
#
# The "does not exist, skipping" notices from --clean --if-exists on a fresh
# database are expected. No downtime is needed: the app tolerates an empty
# cache, it just refetches.

set -euo pipefail

COMPOSE_FILE="${COMPOSE_FILE:-/opt/overfast-api/docker-compose.yml}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/overfast}"
KEEP_DAYS="${KEEP_DAYS:-7}"
# These tables must appear in the archive's table of contents. Checking the
# dump is *readable and complete* beats checking it is big: a byte-count floor
# has to be guessed, and it rejects a legitimately small database — exactly the
# state right after the volume loss this backup exists for.
REQUIRED_TABLES="${REQUIRED_TABLES:-player_profiles static_data player_snapshots hero_stats_snapshots}"

# Not in .env: docker compose hands that file to the app containers, which have no
# business holding the backup credentials.
OFFSITE_ENV="${OFFSITE_ENV:-/etc/overfast-backup.env}"

log() { echo "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] $*"; }

# Cron's non-zero exit goes nowhere on this host, so a failure is posted to the
# same webhook the health check uses.
report_failure() {
    local webhook message
    message="OverFast backup FAILED on $(hostname), see /var/log/overfast-backup.log."
    log "$message"
    webhook=$(grep -oE '^ALERT_WEBHOOK_URL=.+' "$(dirname "$COMPOSE_FILE")/.env" 2>/dev/null | cut -d= -f2- || true)
    [ -n "$webhook" ] || return 0
    curl -sf -m 10 -o /dev/null -H "Content-Type: application/json" \
        -d "{\"text\":\"$message\",\"content\":\"$message\"}" "$webhook" \
        || log "WARNING: alert webhook POST failed"
}
trap '[ $? -eq 0 ] || report_failure' EXIT

mkdir -p "$BACKUP_DIR"

STAMP=$(date -u '+%Y%m%dT%H%M%SZ')
TARGET="${BACKUP_DIR}/overfast-${STAMP}.dump"

# Written to .part first so a crashed or half-written dump is never mistaken for
# a usable backup by the rotation below.
log "Dumping to ${TARGET}..."
docker compose -f "$COMPOSE_FILE" exec -T postgres \
    sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' >"${TARGET}.part"

# pg_restore --list parses the archive header and TOC, so it fails on a
# truncated, corrupt or non-archive file — including the case where pg_dump
# wrote an error message to stdout instead of a dump.
if ! TOC=$(docker compose -f "$COMPOSE_FILE" exec -T postgres \
    pg_restore --list 2>/dev/null <"${TARGET}.part"); then
    rm -f "${TARGET}.part"
    log "ERROR: dump is not a readable pg_dump archive — discarded."
    exit 1
fi

for TABLE in $REQUIRED_TABLES; do
    if ! printf '%s\n' "$TOC" | grep -q "TABLE DATA public ${TABLE} "; then
        rm -f "${TARGET}.part"
        log "ERROR: dump has no data for '${TABLE}' — discarded."
        exit 1
    fi
done

SIZE=$(wc -c <"${TARGET}.part" | tr -d ' ')
mv "${TARGET}.part" "$TARGET"
log "Wrote ${TARGET} (${SIZE} bytes, archive verified)."

# Rotate. Only completed dumps are considered, and only after a good one landed
# above — so a run of failures can never leave us with nothing.
DELETED=$(find "$BACKUP_DIR" -maxdepth 1 -name 'overfast-*.dump' -type f \
    -mtime "+${KEEP_DAYS}" -print -delete | wc -l | tr -d ' ')
log "Rotation: removed ${DELETED} dump(s) older than ${KEEP_DAYS} days."

KEPT=$(find "$BACKUP_DIR" -maxdepth 1 -name 'overfast-*.dump' -type f | wc -l | tr -d ' ')
log "${KEPT} backup(s) on disk."

# Last, so an unreachable bucket never blocks the local dump or its rotation.
if [ ! -f "$OFFSITE_ENV" ]; then
    log "Done. No off-site copy: ${OFFSITE_ENV} does not exist."
    exit 0
fi

# shellcheck source=/dev/null
. "$OFFSITE_ENV"
: "${S3_BUCKET_URL:?}" "${S3_REGION:?}" "${S3_ACCESS_KEY_ID:?}" "${S3_SECRET_ACCESS_KEY:?}"

# The checksum makes the server reject a body damaged in transit. The credentials
# go through stdin to stay out of the process list.
SHA256=$(sha256sum "$TARGET" | cut -d' ' -f1)
log "Uploading to ${S3_BUCKET_URL}..."
# Judged by the HTTP status: curl 8.14.1 exits 0 on a 403 when --fail and --retry
# are combined.
STATUS=$(printf 'user = "%s:%s"\n' "$S3_ACCESS_KEY_ID" "$S3_SECRET_ACCESS_KEY" \
    | curl --config - -sS --retry 3 --connect-timeout 10 --max-time 600 \
        -o /dev/null -w '%{http_code}' \
        --aws-sigv4 "aws:amz:${S3_REGION}:s3" \
        -H "x-amz-content-sha256: ${SHA256}" \
        -T "$TARGET" "${S3_BUCKET_URL}/$(basename "$TARGET")") || true
if [ "$STATUS" != 200 ]; then
    log "ERROR: upload failed (HTTP ${STATUS}), the dump exists only on this server."
    exit 1
fi
log "Done. Off-site copy stored."
