#!/usr/bin/env bash
# Run once on a fresh Ubuntu 24.04 Azure VM, from the copied project folder:
#     sudo bash deploy/azure/setup.sh vfc.indiasouthcentral.cloudapp.azure.com [more addresses, e.g. vfc.example.com]
# Safe to run again after copying new code (it reinstalls packages and restarts the server).
set -euo pipefail
: "${1:?Give the address of the VM, e.g. vfc.indiasouthcentral.cloudapp.azure.com}"
DOMAINS="$(printf '%s, ' "$@")"; DOMAINS="${DOMAINS%, }"     # every address gets its own HTTPS certificate
DOMAIN="$1"
SRC="$(cd "$(dirname "$0")/../.." && pwd)"

echo "== packages"
apt-get update -q
apt-get install -y -q python3 python3-venv rsync debian-keyring debian-archive-keyring apt-transport-https curl gnupg
if ! command -v caddy >/dev/null; then
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -q && apt-get install -y -q caddy
fi

echo "== 1 GB swap (a B1s has 1 GB of memory)"
if [ ! -f /swapfile ]; then
  fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo "== the vfc user, code in /opt/vfc, data in /var/lib/vfc"
id vfc >/dev/null 2>&1 || useradd --system --home /var/lib/vfc --shell /usr/sbin/nologin vfc
mkdir -p /opt/vfc /var/lib/vfc
if [ "$SRC" != "/opt/vfc" ]; then
  rsync -a --delete --exclude .venv --exclude data --exclude 'data 2' --exclude handoff --exclude .git \
        --exclude credentials.json --exclude graphify-out --exclude __pycache__ "$SRC"/ /opt/vfc/
fi
python3 -m venv /opt/vfc/.venv
/opt/vfc/.venv/bin/pip install -q --upgrade pip
/opt/vfc/.venv/bin/pip install -q -r /opt/vfc/deploy/azure/requirements-azure.txt
chown -R vfc:vfc /var/lib/vfc

if [ ! -f /etc/vfc.env ]; then
  cp /opt/vfc/deploy/azure/vfc.env.example /etc/vfc.env && chmod 600 /etc/vfc.env
  echo
  echo "!! Fill in /etc/vfc.env now (sudo nano /etc/vfc.env), then run this script again."
  exit 1
fi
if grep -q CHANGE-ME /etc/vfc.env; then
  echo "!! /etc/vfc.env still has CHANGE-ME values. Fill them in (sudo nano /etc/vfc.env) and run again."; exit 1
fi

echo "== the monitor command"
cat > /usr/local/bin/monitor <<END
#!/bin/sh
# Made by deploy/azure/setup.sh: the live status of the VFC server. q quits.
exec /opt/vfc/.venv/bin/python /opt/vfc/tools/monitor.py --site "$DOMAIN" "\$@"
END
chmod 755 /usr/local/bin/monitor

echo "== server and HTTPS"
cp /opt/vfc/deploy/azure/vfc.service /etc/systemd/system/vfc.service
sed "s/VFC_DOMAIN/$DOMAINS/" /opt/vfc/deploy/azure/Caddyfile > /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable --now vfc && systemctl restart vfc
systemctl enable --now caddy && systemctl reload caddy || systemctl restart caddy
sleep 3
systemctl --no-pager --lines=5 status vfc || true
echo
echo "Done. Open https://$DOMAIN (the certificate can take a minute the first time)."
echo "Live status: monitor      Logs: journalctl -u vfc -f      Health: curl -s https://$DOMAIN/api/health"
