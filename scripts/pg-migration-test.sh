#!/bin/bash
# End-to-end check of the postgres 18 to 19 move: the deploy gate blocks before
# it, the migration keeps the data, and the gate passes after it.
#
# Expects a .env, as left behind by scripts/smoke-test.sh. Deletes the stack's
# volumes, so outside CI it only runs under a throwaway project name:
#   COMPOSE_PROJECT_NAME=pgtest bash scripts/pg-migration-test.sh
set -euo pipefail

PROJECT="${COMPOSE_PROJECT_NAME:-overfast-api}"
if [ "${CI:-}" != "true" ] && [ "$PROJECT" = "overfast-api" ]; then
    echo "Refusing to delete the volumes of the real project outside CI." >&2
    exit 1
fi

VOLUME="${PROJECT}_postgres-data"
SEED="${PROJECT}-pg18-seed"
PG_USER="${POSTGRES_USER:-overfast}"
PG_DB="${POSTGRES_DB:-overfast}"

docker compose down -v --remove-orphans
# Not in docker-compose.yml any more, so compose does not remove it.
docker volume rm -f "$VOLUME" >/dev/null

echo "=== Seeding a postgres 18 cluster in $VOLUME ==="
docker volume create "$VOLUME" >/dev/null
docker run -d --name "$SEED" -e POSTGRES_USER="$PG_USER" -e POSTGRES_DB="$PG_DB" \
    -e POSTGRES_PASSWORD=seed -v "$VOLUME":/var/lib/postgresql postgres:18-alpine >/dev/null
for _ in $(seq 1 60); do
    docker logs "$SEED" 2>&1 | grep 'PostgreSQL init process complete' >/dev/null \
        && docker exec "$SEED" pg_isready -U "$PG_USER" -d "$PG_DB" >/dev/null 2>&1 && break
    sleep 1
done
# The real schema, with non-ASCII names: that is what has to survive the move.
docker exec -i "$SEED" psql -q -U "$PG_USER" -d "$PG_DB" -v ON_ERROR_STOP=1 \
    <app/adapters/storage/schema.sql
docker exec "$SEED" psql -U "$PG_USER" -d "$PG_DB" -v ON_ERROR_STOP=1 -c \
    "INSERT INTO player_snapshots (player_id, last_updated_blizzard, data)
     SELECT '小明-' || i, i, jsonb_build_object('i', i, 'name', '小明')
     FROM generate_series(1, 500) i;"
DIGEST="SELECT count(*) || ' ' || md5(string_agg(s::text, '|' ORDER BY player_id COLLATE \"C\")) FROM player_snapshots s"
BEFORE="$(docker exec "$SEED" psql -U "$PG_USER" -d "$PG_DB" -tAc "$DIGEST")"
docker stop "$SEED" >/dev/null
docker rm "$SEED" >/dev/null

echo "=== The deploy gate must block an unmigrated host ==="
if bash scripts/check-pg-migration.sh; then
    echo "::error::the deploy gate let an unmigrated cluster through"
    exit 1
fi

echo "=== Migrating ==="
BACKUP_DIR="$(mktemp -d)" bash scripts/migrate-postgres-19.sh

echo "=== The deploy gate must pass now, and the data must be there ==="
bash scripts/check-pg-migration.sh

psql_q() { docker compose exec -T postgres psql -U "$PG_USER" -d "$PG_DB" -tAc "$1"; }
AFTER="$(psql_q "$DIGEST")"
VERSION="$(psql_q 'SHOW server_version_num')"
[ "$BEFORE" = "$AFTER" ] || { echo "::error::data differs: $BEFORE vs $AFTER"; exit 1; }
[ "${AFTER%% *}" = "500" ] || { echo "::error::expected 500 rows, got $AFTER"; exit 1; }
[ "${VERSION:0:2}" = "19" ] || { echo "::error::expected postgres 19, got $VERSION"; exit 1; }

docker run --rm -v "$VOLUME":/v:ro --entrypoint sh postgres:18-alpine -c '[ -f /v/18/docker/PG_VERSION ]' \
    || { echo "::error::the postgres 18 cluster is gone"; exit 1; }

echo "Postgres migration verified."
