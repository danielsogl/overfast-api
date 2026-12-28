#!/bin/bash
# Full-stack smoke test: boots the compose stack from .env.dist defaults and
# validates the static endpoints end to end through nginx.
#
# Single source of truth for build.yml (pull requests) and release.yaml
# (deploy gate). These used to carry their own copy of this logic and drifted
# apart — the release copy was missing the POSTGRES_PASSWORD line, which let a
# credential mismatch reach the deploy gate unnoticed.
#
# Runnable locally: `bash scripts/smoke-test.sh`. An existing .env is put back
# on exit; the compose stack is left up on purpose, for inspection.
set -euo pipefail

# Port is overridable because this script advertises itself as runnable by
# hand, and 8080 is the single most contended port on a developer machine —
# anything else already listening there aborted the run at `compose up`,
# after the full image build. CI leaves both unset and gets the old values.
APP_PORT="${APP_PORT:-8080}"
BASE_URL="${BASE_URL:-http://localhost:$APP_PORT}"
TIMEOUT="${TIMEOUT:-150}"
INTERVAL=5
ERRORS=0

fetch() {
    curl -sf --compressed "$BASE_URL$1"
}

fail() {
    echo "  FAIL: $1"
    ERRORS=$((ERRORS + 1))
}

# ── Step 1: .env from shipped defaults ───────────────────────────────────────
# .env.dist ships POSTGRES_PASSWORD empty on purpose
# (docker-compose.yml requires it via ${VAR:?}), so supply a test value.
echo "=== Creating .env from defaults ==="

# Put a developer's .env back whatever happens. A backup alone was not enough:
# nothing ever read it again, so a hand-run left the machine pointing at
# ci-test-password until someone noticed. Both files are gitignored, so
# `git status` stays clean and the damage is invisible to the usual checks.
#
# EXIT rather than a line at the end, because `set -e` makes the abort the
# likely path: a Docker daemon that is not running fails `compose build` two
# steps below, which is *after* the overwrite. The trap fires there too.
#
# `mv` rather than `cp`: it restores and removes the backup in one step, so a
# second run cannot find a stale one and restore last week's file.
restore_env() {
    [ -f .env.smoke-backup ] && mv -f .env.smoke-backup .env
    # Never let the trap decide the script's exit code.
    return 0
}

# Armed only when there was something to save. CI checks out a tree with no
# .env — nothing to restore there, and the generated one is wanted by any
# `docker compose` step the workflow runs after this script.
#
# Plain `[ -f .env ] && ...` would abort under `set -e` when no .env exists.
if [ -f .env ]; then
    cp .env .env.smoke-backup
    trap restore_env EXIT
    echo "  existing .env saved to .env.smoke-backup, restored on exit"
fi
# One non-in-place pass: `sed -i'' -e` is read by BSD sed (macOS) as a backup
# suffix of "-e", which left a credential-carrying .env-e behind on every run.
#
# The burst is raised because this script is one IP firing a scripted sweep of
# the whole API back to back — nothing like the traffic the limiter exists to
# shape. At the shipped burst=5 the ETag section ran out of tokens and got a
# 429 instead of a 304, intermittently, depending on how fast the runner
# answered the preceding requests. Nothing here asserts the limiter, so the
# number is free to move.
sed -e "s/^APP_PORT=.*/APP_PORT=$APP_PORT/" \
    -e 's/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=ci-test-password/' \
    -e 's/^RATE_LIMIT_PER_IP_BURST=.*/RATE_LIMIT_PER_IP_BURST=200/' \
    .env.dist > .env

# ── Step 2: Build and start ──────────────────────────────────────────────────
echo "=== Building and starting services ==="
docker compose build
docker compose up -d

# ── Step 3: Wait for the core services ───────────────────────────────────────
echo "=== Waiting for core services (app, nginx, valkey) ==="
SERVICES="app nginx valkey"
READY=false

for i in $(seq 1 $((TIMEOUT / INTERVAL))); do
    HEALTHY=0
    for SERVICE in $SERVICES; do
        STATUS=$(docker compose ps --format json | jq -rs \
            "[.[] | select(.Service == \"$SERVICE\")] | .[0].Health // \"starting\"")
        [ "$STATUS" = "healthy" ] && HEALTHY=$((HEALTHY + 1))
    done

    echo "[$((i * INTERVAL))/${TIMEOUT}s] $HEALTHY/3 services healthy"
    if [ "$HEALTHY" -eq 3 ]; then
        READY=true
        break
    fi
    sleep $INTERVAL
done

if [ "$READY" != true ]; then
    echo "::error::Services did not become healthy within ${TIMEOUT}s"
    docker compose ps
    docker compose logs --tail=200
    exit 1
fi

# ── Step 4: Validate the static endpoints ────────────────────────────────────
# Every check is non-fatal so one run reports every problem at once; the
# accumulated ERRORS count decides the exit status.
echo "=== GET / ==="
BODY=$(fetch "/") || fail "/ not reachable"
echo "$BODY" | jq -e '.status == "ok"' >/dev/null || fail "/ did not report status ok"

# overwatch_app generates its API client from this schema.
echo "=== GET /openapi.json ==="
BODY=$(fetch "/openapi.json") || fail "/openapi.json not reachable"
echo "$BODY" | jq -e '.openapi' >/dev/null || fail "missing openapi version field"
echo "$BODY" | jq -e '.paths | keys | length > 5' >/dev/null || fail "too few paths in spec"

echo "=== GET /roles ==="
BODY=$(fetch "/roles") || fail "/roles not reachable"
COUNT=$(echo "$BODY" | jq 'length')
[ "$COUNT" -eq 3 ] || fail "expected 3 roles, got $COUNT"
KEYS=$(echo "$BODY" | jq -r '.[].key' | sort | tr '\n' ',')
[ "$KEYS" = "damage,support,tank," ] || fail "role keys mismatch: $KEYS"
echo "$BODY" | jq -e 'all(has("key","name","icon","description"))' >/dev/null \
    || fail "roles missing required fields"
echo "$BODY" | jq -e 'all(.icon | startswith("http"))' >/dev/null \
    || fail "role icons are not valid URLs"
echo "  $COUNT roles"

echo "=== GET /gamemodes ==="
BODY=$(fetch "/gamemodes") || fail "/gamemodes not reachable"
COUNT=$(echo "$BODY" | jq 'length')
[ "$COUNT" -ge 10 ] || fail "expected >=10 gamemodes, got $COUNT"
echo "$BODY" | jq -e 'all(has("key","name","icon","description","screenshot"))' >/dev/null \
    || fail "gamemodes missing required fields"
echo "$BODY" | jq -e 'all(.description | length > 10)' >/dev/null \
    || fail "gamemode descriptions too short or empty"
echo "$BODY" | jq -e 'map(.key) | contains(["control","escort","push"])' >/dev/null \
    || fail "known gamemodes (control, escort, push) not found"
echo "  $COUNT gamemodes"

echo "=== GET /maps ==="
BODY=$(fetch "/maps") || fail "/maps not reachable"
COUNT=$(echo "$BODY" | jq 'length')
[ "$COUNT" -ge 40 ] || fail "expected >=40 maps, got $COUNT"
echo "$BODY" | jq -e 'all(has("key","name","screenshot","gamemodes","location"))' >/dev/null \
    || fail "maps missing required fields"
echo "$BODY" | jq -e 'all(.gamemodes | length >= 1)' >/dev/null \
    || fail "some maps have no gamemodes"
echo "$BODY" | jq -e 'all(.screenshot | startswith("http"))' >/dev/null \
    || fail "map screenshots are not valid URLs"
echo "$BODY" | jq -e 'map(.key) | contains(["ilios","dorado","kings-row"])' >/dev/null \
    || fail "known maps (ilios, dorado, kings-row) not found"
echo "  $COUNT maps"

echo "=== GET /heroes ==="
BODY=$(fetch "/heroes") || fail "/heroes not reachable"
COUNT=$(echo "$BODY" | jq 'length')
[ "$COUNT" -ge 40 ] || fail "expected >=40 heroes, got $COUNT"
echo "$BODY" | jq -e 'all(has("key","name","portrait","role"))' >/dev/null \
    || fail "heroes missing required fields"
echo "$BODY" | jq -e 'all(.role | IN("damage","support","tank"))' >/dev/null \
    || fail "heroes have invalid roles"
echo "$BODY" | jq -e 'all(.portrait | startswith("http"))' >/dev/null \
    || fail "hero portraits are not valid URLs"
echo "$BODY" | jq -e 'map(.key) | contains(["ana","tracer","reinhardt"])' >/dev/null \
    || fail "known heroes (ana, tracer, reinhardt) not found"
for ROLE in damage support tank; do
    ROLE_COUNT=$(echo "$BODY" | jq "[.[] | select(.role == \"$ROLE\")] | length")
    [ "$ROLE_COUNT" -ge 5 ] || fail "only $ROLE_COUNT $ROLE heroes (expected >=5)"
done
echo "  $COUNT heroes"

# ── Static assets, as actually served ────────────────────────────────────────
#
# The unit tests assert every CSV row has its file in the repo. Nothing checked
# that nginx serves it — and for two months it did not: `static` was a named
# volume, which Docker fills from the image only when the volume is FIRST
# created, so neon-junction.jpg 404ed in production from the day it was added
# while every test stayed green.
echo "=== Static assets served by nginx ==="
ASSET_404=0
CHECKED=0
while IFS=, read -r KEY _ || [ -n "$KEY" ]; do
    [ "$KEY" = "key" ] && continue
    CHECKED=$((CHECKED + 1))
    CODE=$(curl -s -o /dev/null -w "%{http_code}" --max-time 10 \
        "${BASE_URL}/static/maps/${KEY}.jpg")
    if [ "$CODE" != "200" ]; then
        echo "  MISSING: /static/maps/${KEY}.jpg -> HTTP $CODE"
        ASSET_404=$((ASSET_404 + 1))
    fi
done < app/domain/utils/data/maps.csv

while IFS=, read -r KEY _ || [ -n "$KEY" ]; do
    [ "$KEY" = "key" ] && continue
    for ASSET in "${KEY}-icon.svg" "${KEY}.avif"; do
        CHECKED=$((CHECKED + 1))
        CODE=$(curl -s -o /dev/null -w "%{http_code}" --max-time 10 \
            "${BASE_URL}/static/gamemodes/${ASSET}")
        if [ "$CODE" != "200" ]; then
            echo "  MISSING: /static/gamemodes/${ASSET} -> HTTP $CODE"
            ASSET_404=$((ASSET_404 + 1))
        fi
    done
done < app/domain/utils/data/gamemodes.csv

[ "$ASSET_404" -eq 0 ] || fail "$ASSET_404 static asset(s) not served"
echo "  $CHECKED assets served"

# ── Trailing-slash redirect ──────────────────────────────────────────────────
#
# The absolute form of this redirect dropped the query string, so
# /heroes/?role=damage answered with every hero instead of the filtered set —
# a wrong result rather than an error, which no status-code check would catch.
# It also emitted the container's own scheme and the client's Host header.
echo "=== Trailing-slash redirect ==="
# The raw header, not curl's %{redirect_url} — that one resolves a relative
# Location against the request URL and so always looks absolute.
LOCATION=$(curl -sI "$BASE_URL/heroes/?role=damage" \
    | tr -d '\r' | awk 'tolower($1) == "location:" { print $2 }')
echo "  Location: $LOCATION"
case "$LOCATION" in
    *"role=damage") ;;
    *) fail "redirect dropped the query string: $LOCATION" ;;
esac
case "$LOCATION" in
    http://*|https://*) fail "redirect is absolute, must be relative: $LOCATION" ;;
esac

REDIRECTED_COUNT=$(curl -sfL --compressed "$BASE_URL/heroes/?role=damage" | jq 'length')
DIRECT_COUNT=$(fetch "/heroes?role=damage" | jq 'length')
[ "$REDIRECTED_COUNT" = "$DIRECT_COUNT" ] \
    || fail "redirect changed the result: $REDIRECTED_COUNT vs $DIRECT_COUNT heroes"
echo "  $DIRECT_COUNT heroes, filter survives the redirect"

# Built from the decoded path, this header carried the raw UTF-8 bytes of a
# Chinese or Korean BattleTag, which is not a valid Location.
CJK_PATH="/players/%E5%B0%8F%E6%98%8E-51234/summary"
LOCATION=$(curl -sI "$BASE_URL$CJK_PATH/" \
    | tr -d '\r' | awk 'tolower($1) == "location:" { print $2 }')
[ "$LOCATION" = "$CJK_PATH" ] || fail "redirect changed the path encoding: $LOCATION"
LOCATION=$(curl -sI --path-as-is "$BASE_URL//example.com/" \
    | tr -d '\r' | awk 'tolower($1) == "location:" { print $2 }')
case "$LOCATION" in
    //*) fail "redirect leaves the site: $LOCATION" ;;
esac

# ── nginx finds what the app cached ──────────────────────────────────────────
#
# The app stores under the sorted, re-encoded query string. nginx used to look
# up the raw one, so parameters in any other order or encoding never hit the
# cache: every such request went to the app, and /heroes/stats on to Blizzard.
# X-Cache-Status cannot show that (the app says "hit" too), the app log can.
echo "=== Cache key does not depend on order or encoding ==="
app_requests() {
    docker compose logs --no-log-prefix app 2>/dev/null | grep -c "GET $1" || true
}

check_same_cache_entry() {
    FIRST="$1"
    SECOND="$2"
    ROUTE="${FIRST%%\?*}?"

    CODE=$(curl -s -o /dev/null -w "%{http_code}" "$BASE_URL$FIRST")
    if [ "$CODE" != "200" ]; then
        echo "  SKIPPED: $FIRST -> HTTP $CODE, nothing was cached"
        return
    fi
    sleep 1  # container logs are not synchronous
    BEFORE=$(app_requests "$ROUTE")
    [ "$BEFORE" -gt 0 ] || fail "no app request logged for $ROUTE, the check proves nothing"
    fetch "$SECOND" >/dev/null || fail "$SECOND not reachable"
    sleep 1
    AFTER=$(app_requests "$ROUTE")
    [ "$BEFORE" = "$AFTER" ] || fail "nginx missed the cache for $SECOND"
    echo "  $SECOND served from cache"
}

check_same_cache_entry "/heroes?role=damage&locale=zh-tw" "/heroes?locale=zh-tw&role=damage"
check_same_cache_entry \
    "/players?order_by=name:asc&name=%E5%B0%8F%E6%98%8E" \
    "/players?name=%e5%b0%8f%e6%98%8e&order_by=name%3Aasc"

# ── Non-GET methods survive nginx ────────────────────────────────────────────
#
# @fallback carried a bare `proxy_method GET` for years, which was harmless
# while every route was a GET. It rewrote the method on every fallback
# request, so the push routes — the first non-GET routes in this API — reached
# FastAPI as GETs and answered 405 in production while pytest stayed green:
# the test client talks to FastAPI directly and never crosses nginx.
#
# The assertion is the method, not the push feature. Any future POST/PUT/PATCH
# route is covered by the same two requests.
echo "=== Non-GET methods through nginx ==="
SMOKE_TOKEN="$(printf '%064x' "$$")"  # an iOS token must be hex
PUT_BODY=$(mktemp)
CODE=$(curl -s -o "$PUT_BODY" -w "%{http_code}" -X PUT \
    -H 'content-type: application/json' \
    -d "{\"token\":\"$SMOKE_TOKEN\",\"platform\":\"ios\",\"locale\":\"en\",\"environment\":\"sandbox\",\"player_ids\":[\"TeKrop-2217\"]}" \
    "$BASE_URL/push/subscriptions")
if [ "$CODE" = "200" ]; then
    WATCHED=$(jq -r '.watched_players' "$PUT_BODY")
    [ "$WATCHED" = "1" ] || fail "PUT /push/subscriptions returned watched_players=$WATCHED"
else
    fail "PUT /push/subscriptions -> HTTP $CODE $(cat "$PUT_BODY")"
fi
rm -f "$PUT_BODY"

CODE=$(curl -s -o /dev/null -w "%{http_code}" -X DELETE \
    "$BASE_URL/push/subscriptions/$SMOKE_TOKEN")
[ "$CODE" = "204" ] || fail "DELETE /push/subscriptions/{token} -> HTTP $CODE"
echo "  PUT and DELETE reach FastAPI unrewritten"

# ── Conditional requests (ETag / If-None-Match) ──────────────────────────────
#
# Two different pieces of software answer a request here, and only one of them
# is FastAPI, so both need their own assertion:
#
#   cache hit  → nginx answers from Valkey inside lua/valkey_handler.lua and
#                reads the ETag out of the cache envelope. FastAPI is never
#                reached, which is precisely why pytest cannot cover it.
#   cache miss → nginx falls through to @fallback and FastAPI's ETagMiddleware
#                hashes the body it just rendered.
#
# /heroes was fetched further up this script, so its api-cache key exists and
# the Lua handler cannot fall through: that request is served from Valkey.
#
# For the miss, undeclared query parameters are deliberately excluded from the
# cache key (app/api/helpers.py::build_cache_key), so nginx looks up a key the
# app never writes. /heroes?etag-smoke=1 is therefore a *repeatable* cache miss,
# which is the only way to send a conditional request to FastAPI twice.
echo "=== ETag / If-None-Match ==="
CACHE_TTL_HEADER=$(awk -F= '/^CACHE_TTL_HEADER=/ { print $2 }' .env)
CACHE_TTL_HEADER="${CACHE_TTL_HEADER:-X-Cache-TTL}"
CONDITIONAL_GET_HEADER=$(awk -F= '/^CONDITIONAL_GET_HEADER=/ { print $2 }' .env)
CONDITIONAL_GET_HEADER="${CONDITIONAL_GET_HEADER:-X-Conditional-Get}"

# A client that never declares itself must never see an ETag — that's the
# whole point of the gate (a pre-4.16.0 client's HTTP stack could otherwise
# still revalidate on its own and get a bodyless 304 it has nothing to
# resolve against). Checked on both paths, same as the capable-client case
# below.
check_no_etag_without_header() {
    LABEL="$1"
    URI="$2"

    ETAG=$(curl -s -D - -o /dev/null "$BASE_URL$URI" \
        | tr -d '\r' | awk 'tolower($1) == "etag:" { print $2 }' || true)
    [ -z "$ETAG" ] || fail "$LABEL: got an ETag on $URI without declaring $CONDITIONAL_GET_HEADER"
}

check_conditional_request() {
    LABEL="$1"
    URI="$2"
    HDR_FILE=$(mktemp)
    BODY_FILE=$(mktemp)

    ETAG=$(curl -s -D - -o /dev/null -H "$CONDITIONAL_GET_HEADER: 1" "$BASE_URL$URI" \
        | tr -d '\r' | awk 'tolower($1) == "etag:" { print $2 }' || true)
    if [ -z "$ETAG" ]; then
        fail "$LABEL: no ETag on $URI"
        rm -f "$HDR_FILE" "$BODY_FILE"
        return
    fi

    CODE=$(curl -s -D "$HDR_FILE" -o "$BODY_FILE" -w "%{http_code}" \
        -H "$CONDITIONAL_GET_HEADER: 1" -H "If-None-Match: $ETAG" "$BASE_URL$URI")
    [ "$CODE" = "304" ] || fail "$LABEL: expected 304 for $URI, got $CODE"
    # An empty body is the entire point: a 304 costs no payload.
    [ ! -s "$BODY_FILE" ] || fail "$LABEL: 304 carried a body"
    # A 304 that dropped these would leave the client worse off than with no
    # ETag at all — it would have nothing left to compute freshness from.
    for HEADER in Cache-Control X-Cache-Status "$CACHE_TTL_HEADER"; do
        grep -qi "^${HEADER}:" "$HDR_FILE" || fail "$LABEL: 304 dropped $HEADER"
    done

    echo "  $LABEL: $URI -> $CODE ($ETAG)"
    rm -f "$HDR_FILE" "$BODY_FILE"
}

# Only what pytest cannot reach is asserted here. That the tag tracks the
# payload is app logic and is covered in tests/api/test_etag.py.
check_no_etag_without_header "cache hit (nginx/Lua)" "/heroes"
check_no_etag_without_header "cache miss (FastAPI)" "/heroes?etag-smoke=1"
check_conditional_request "cache hit (nginx/Lua)" "/heroes"
check_conditional_request "cache miss (FastAPI)" "/heroes?etag-smoke=1"

echo ""
if [ "$ERRORS" -gt 0 ]; then
    echo "::error::$ERRORS validation error(s)"
    docker compose logs --tail=200
    exit 1
fi
echo "All endpoint validations passed."
