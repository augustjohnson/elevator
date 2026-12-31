#!/usr/bin/env bash
# Sets up LXD for worker VMs: their storage, their network and the rules
# that fence it in, and the profile every worker starts from. Safe to re-run:
# each run puts the network rules and profile back to what's written here.
#
#   sudo /opt/elevator/host/workers.sh
#
# The worker network reaches only four ports on this machine (Gitea, the two
# proxies and the app's API). Nothing else: not the home network, not the internet, and no
# outside DNS. Everything a job needs from outside goes through the proxies.
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "run with sudo"; exit 1; }

VG=ubuntu-vg
THINPOOL=lxd-pool
POOL_SIZE=150G
GATEWAY=10.77.0.1
# Gitea, the egress proxy, the model proxy, the app's API.
PORTS=3000,3128,8080,8081

log() { echo "workers: $*"; }

# Storage: a thin pool in the disk space the installer left unused, so VM
# disks stay off the root volume and snapshots are cheap.
if ! lvs "$VG/$THINPOOL" >/dev/null 2>&1; then
  lvcreate --type thin-pool -L "$POOL_SIZE" -n "$THINPOOL" "$VG"
  log "created thin pool $VG/$THINPOOL ($POOL_SIZE)"
fi
if ! lxc storage show workers >/dev/null 2>&1; then
  # force_reuse: the volume group also holds the root volume.
  lxc storage create workers lvm source="$VG" lvm.thinpool_name="$THINPOOL" \
    lvm.vg.force_reuse=true
  log "created storage pool workers"
fi

# Network: a bridge with no NAT and no IPv6, so there's no route out.
# no-resolv stops LXD's dnsmasq forwarding DNS, which would otherwise be a
# way to send data out.
if ! lxc network show workers >/dev/null 2>&1; then
  lxc network create workers ipv4.address="$GATEWAY/24" ipv4.nat=false \
    ipv6.address=none
  log "created network workers"
fi
lxc network set workers raw.dnsmasq="no-resolv"

# The fence: workers may open connections to the four ports on the gateway
# and nothing else. LXD itself still allows DHCP to the gateway. Rules are
# stateful, so replies come back.
lxc network acl show workers-egress >/dev/null 2>&1 || lxc network acl create workers-egress
lxc network acl edit workers-egress <<EOF
description: Workers reach only Gitea, the two proxies and the app API on this machine
egress:
- action: allow
  description: Gitea, egress proxy, model proxy, app API
  protocol: tcp
  destination: $GATEWAY/32
  destination_port: $PORTS
  state: enabled
ingress: []
EOF
lxc network set workers security.acls=workers-egress \
  security.acls.default.egress.action=reject \
  security.acls.default.ingress.action=reject

# Profile: what every worker VM gets.
lxc profile show worker >/dev/null 2>&1 || lxc profile create worker
lxc profile edit worker <<EOF
description: Worker VM, fenced in on the workers network
config:
  limits.cpu: "2"
  limits.memory: 3GiB
devices:
  root:
    type: disk
    path: /
    pool: workers
    size: 30GiB
  eth0:
    type: nic
    network: workers
    name: eth0
EOF

log "ready"
