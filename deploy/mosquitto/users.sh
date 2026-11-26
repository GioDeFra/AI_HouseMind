#!/bin/sh
# Creates one MQTT user per service with a random password, the key of the services' internal API and the
# Grafana admin password, the first time only. Runs in the mosquitto image (it has mosquitto_passwd); the
# passwords stay in the "secrets" volume.
set -eu
DIR=/run/housemind/secrets
mkdir -p "$DIR"
for service in connector forecaster planner assistant web; do
    if [ ! -s "$DIR/$service" ]; then
        head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$DIR/$service"
        # readable only by the services' user (uid 10001 in the services image)
        chown 10001 "$DIR/$service"
        chmod 0400 "$DIR/$service"
    fi
done
if [ ! -s "$DIR/api" ]; then
    head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$DIR/api"
    chown 10001 "$DIR/api"
    chmod 0400 "$DIR/api"
fi
if [ ! -s "$DIR/grafana" ]; then
    head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$DIR/grafana"
    chown 472 "$DIR/grafana"  # the grafana user in its image
    chmod 0400 "$DIR/grafana"
fi
rm -f "$DIR/passwd.new"
touch "$DIR/passwd.new"
chmod 0600 "$DIR/passwd.new"
for service in connector forecaster planner assistant web; do
    mosquitto_passwd -b "$DIR/passwd.new" "$service" "$(cat "$DIR/$service")"
done
chown 1883:1883 "$DIR/passwd.new"
mv "$DIR/passwd.new" "$DIR/passwd"
