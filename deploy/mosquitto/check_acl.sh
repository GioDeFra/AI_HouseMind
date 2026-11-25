#!/bin/sh
# Checks the broker against the real mosquitto: no anonymous access, each service only on its topics.
# Run from the repository root: sh deploy/mosquitto/check_acl.sh (also run by the CI).
set -eu
COMPOSE="docker compose -f deploy/compose.yaml"
$COMPOSE up -d mosquitto >/dev/null
trap '$COMPOSE down -v >/dev/null 2>&1' EXIT
run() { $COMPOSE exec -T mosquitto sh -c "$1"; }
password() { echo "\$(cat /run/housemind/secrets/$1)"; }

# wait until the broker accepts a known user (up to 30 s), so a slow start is not taken for a failure
for _ in $(seq 30); do
    run "mosquitto_pub -h localhost -u web -P $(password web) -t housemind/health/web -m ready" 2>/dev/null && break
    sleep 1
done

# a message on the commands topic must arrive only from the planner
listen() {
    run "mosquitto_sub -h localhost -u web -P $(password web) -t housemind/commands/request -C 1 -W 4" 2>/dev/null || true
}
publish() {
    run "mosquitto_pub -h localhost -u $1 -P $(password "$1") -t housemind/commands/request -m '$2'" 2>/dev/null || true
}

fail=0
(sleep 1; publish forecaster from-forecaster) & got=$(listen); wait
[ -z "$got" ] && echo "ok: the forecaster cannot ask for commands" || { echo "FAIL: forecaster published '$got'"; fail=1; }
(sleep 1; publish planner from-planner) & got=$(listen); wait
[ "$got" = "from-planner" ] && echo "ok: the planner can ask for commands" || { echo "FAIL: planner message lost"; fail=1; }
if run "mosquitto_pub -h localhost -t housemind/commands/request -m anonymous" 2>/dev/null; then
    echo "FAIL: anonymous client accepted"; fail=1
else
    echo "ok: anonymous clients are refused"
fi
if run "mosquitto_pub -h localhost -u planner -P wrong -t housemind/health/planner -m x" 2>/dev/null; then
    echo "FAIL: wrong password accepted"; fail=1
else
    echo "ok: a wrong password is refused"
fi
exit $fail
