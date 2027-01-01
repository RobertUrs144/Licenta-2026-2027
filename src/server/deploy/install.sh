#!/bin/bash
# Installs or updates the server on Debian 13. Run it on the server, in the root of the repository:
#   sudo src/server/deploy/install.sh HOSTNAME PUBLIC_IP
# It can be repeated: secrets and data are kept. Not during a measurement series.
set -euo pipefail
host=${1:?hostname missing} public_ip=${2:?public IP address missing}
[ "$(id -u)" = 0 ] || { echo "run it with sudo"; exit 1; }
[ -f src/server/app.py ] || { echo "run it in the root of the repository"; exit 1; }
here=src/server/deploy

apt-get update -q
apt-get install -y -q postgresql caddy coturn python3-venv unattended-upgrades
id fall >/dev/null 2>&1 || useradd --system --home-dir /opt/fall-server --shell /usr/sbin/nologin fall

# Database: the system user "fall" is the only one who can log in, without a password.
runuser -u postgres -- psql -tAc "SELECT 1 FROM pg_roles WHERE rolname = 'fall'" | grep -q 1 ||
    runuser -u postgres -- createuser fall
runuser -u postgres -- psql -tAc "SELECT 1 FROM pg_database WHERE datname = 'fall'" | grep -q 1 ||
    runuser -u postgres -- createdb --owner=fall fall

install -d -m 755 /opt/fall-server
install -d -m 700 /etc/fall-server
[ -s /etc/fall-server/turn_secret ] ||
    (umask 077 && head -c 32 /dev/urandom | base64 | tr -d '/+=\n' > /etc/fall-server/turn_secret)
(umask 077 && echo "SERVER_TURN_URLS=turn:$host:3478?transport=udp turn:$host:3478?transport=tcp" > /etc/fall-server/env)

[ -d /opt/fall-server/venv ] || python3 -m venv /opt/fall-server/venv
/opt/fall-server/venv/bin/pip install -q --disable-pip-version-check -r requirements-server.txt
rm -rf /opt/fall-server/app.new
cp -r src/server /opt/fall-server/app.new
chmod -R u=rwX,go=rX /opt/fall-server/app.new
rm -rf /opt/fall-server/app.old
[ ! -d /opt/fall-server/app ] || mv /opt/fall-server/app /opt/fall-server/app.old
mv /opt/fall-server/app.new /opt/fall-server/app

install -m 644 $here/Caddyfile /etc/caddy/Caddyfile
install -d /etc/systemd/system/caddy.service.d
printf '[Service]\nEnvironment=SERVER_HOST=%s\n' "$host" > /etc/systemd/system/caddy.service.d/host.conf
private_ip=$(ip -4 route get 1.1.1.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p')
install -m 640 -o root -g turnserver /dev/null /etc/turnserver.conf
sed -e "s|@HOST@|$host|; s|@PUBLIC_IP@|$public_ip|; s|@PRIVATE_IP@|$private_ip|" \
    -e "s|@TURN_SECRET@|$(cat /etc/fall-server/turn_secret)|" $here/turnserver.conf.template > /etc/turnserver.conf
install -m 644 $here/fall-server.service $here/fall-backup.service $here/fall-backup.timer /etc/systemd/system/

systemctl daemon-reload
systemctl enable -q postgresql fall-server caddy coturn fall-backup.timer
systemctl start postgresql fall-backup.timer
systemctl restart fall-server caddy coturn
for _ in $(seq 20); do
    sleep 1
    if curl -fsS http://127.0.0.1:8000/healthz; then
        echo; echo "running; now check https://$host/healthz from another computer"
        exit 0
    fi
done
echo "the server does not answer; see: journalctl -u fall-server -n 50"
exit 1
