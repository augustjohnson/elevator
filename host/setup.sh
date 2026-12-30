#!/usr/bin/env bash
# One-time bootstrap for the machine. Safe to re-run.
#
#   sudo git clone https://github.com/augustjohnson/elevator.git /opt/elevator
#   sudo /opt/elevator/host/setup.sh
#
# Uses only packages from the Ubuntu archive, so unattended-upgrades keeps
# them patched.
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "run with sudo"; exit 1; }
REPO=$(cd "$(dirname "$0")/.." && pwd)
if [[ $REPO != /opt/elevator ]]; then
  echo "note: cron expects the repo at /opt/elevator (found $REPO)"
fi

apt-get update
apt-get install -y docker.io docker-compose-v2 unattended-upgrades git curl python3
systemctl enable --now docker

# The rootless Gitea image runs as uid 1000 inside the container.
install -d -o 1000 -g 1000 -m 0750 /srv/elevator/gitea/data /srv/elevator/gitea/config
install -d -m 0700 /srv/elevator/grants /srv/elevator/caddy/etc /srv/elevator/caddy/data
install -d -m 0755 /srv/elevator/squid/etc
[[ -f /srv/elevator/jobs.toml ]] || install -m 0600 "$REPO/host/jobs.toml.example" /srv/elevator/jobs.toml
chmod +x "$REPO"/bin/*

if [[ ! -f $REPO/.env ]]; then
  install -m 0600 "$REPO/.env.example" "$REPO/.env"
  key=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
  sed -i "s/^GITEA_SECRET_KEY=.*/GITEA_SECRET_KEY=$key/" "$REPO/.env"
  echo "Created $REPO/.env with a generated Gitea secret key."
fi

# LXD comes as a snap and refreshes itself; it runs the worker VMs.
snap list lxd >/dev/null 2>&1 || snap install lxd
"$REPO/host/workers.sh"

"$REPO/bin/elevator-reconcile"
