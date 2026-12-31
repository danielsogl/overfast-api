#!/bin/bash
# scripts/backup-postgres.sh must store an identical copy of the dump in an S3
# bucket, and must fail loudly, keeping the local dump, when the upload fails.
#
# Expects the compose stack to be up (e.g. after scripts/smoke-test.sh).
set -euo pipefail

WORK="$(mktemp -d)"
S3_NAME="overfast-backup-test-s3"
trap 'docker rm -f "$S3_NAME" >/dev/null 2>&1 || true; rm -rf "$WORK"' EXIT

docker run -d --name "$S3_NAME" -p 127.0.0.1::9000 \
    -e RUSTFS_ACCESS_KEY=testkey -e RUSTFS_SECRET_KEY=testsecret \
    rustfs/rustfs:1.0.3 >/dev/null
BUCKET_URL="http://$(docker port "$S3_NAME" 9000/tcp | head -1)/dumps"

s3() { curl -sf --aws-sigv4 "aws:amz:nbg1:s3" -u testkey:testsecret "$@"; }

for _ in $(seq 30); do
    s3 -X PUT "$BUCKET_URL" && break
    sleep 1
done

write_config() {
    printf 'S3_BUCKET_URL=%s\nS3_REGION=nbg1\nS3_ACCESS_KEY_ID=testkey\nS3_SECRET_ACCESS_KEY=%s\n' \
        "$BUCKET_URL" "$1" >"$WORK/offsite.env"
}
run_backup() {
    COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.yml}" BACKUP_DIR="$1" OFFSITE_ENV="$WORK/offsite.env" \
        bash scripts/backup-postgres.sh
}

echo "=== Off-site copy is identical to the local dump ==="
write_config testsecret
run_backup "$WORK/good"
DUMP=$(ls "$WORK/good")
s3 -o "$WORK/downloaded" "$BUCKET_URL/$DUMP"
cmp "$WORK/good/$DUMP" "$WORK/downloaded"

echo "=== A rejected upload fails the run and keeps the local dump ==="
write_config wrongsecret
if run_backup "$WORK/bad"; then
    echo "::error::the backup reported success although the upload was rejected"
    exit 1
fi
ls "$WORK/bad"/overfast-*.dump >/dev/null
echo "Off-site backup verified."
