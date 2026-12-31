# On the router

Per-device bandwidth for the router report. Nothing is installed from the
package feeds: the router's own firewall counts the bytes.

- **`50-elevator-acct.nft`** goes in `/etc/nftables.d/`. OpenWrt's firewall
  loads it on every start. It counts bytes per LAN address, both ways, for
  traffic that crosses the router, and never drops anything. Flow offloading
  must stay off, since offloaded connections skip it.
- **`elevator-counters`** goes in `/usr/libexec/`. It prints the counters, the
  neighbour table and the DHCP leases, and changes nothing.
- **elevator's key** may run only that script.

## Install

From a computer that has this repo, with the router's root password. `ROUTER`
is the router's address, the machine's default gateway:

```
ROUTER=$(ip -4 route show default | awk '{print $3; exit}')
ssh root@$ROUTER 'cat > /etc/nftables.d/50-elevator-acct.nft' < router/50-elevator-acct.nft
ssh root@$ROUTER 'cat > /usr/libexec/elevator-counters && chmod 755 /usr/libexec/elevator-counters' < router/elevator-counters
ssh root@$ROUTER 'if fw4 check; then fw4 reload; else rm -f /etc/nftables.d/50-elevator-acct.nft; fi'
ssh root@$ROUTER 'grep -q elevator /etc/sysupgrade.conf || printf "/etc/nftables.d/50-elevator-acct.nft\n/usr/libexec/elevator-counters\n" >> /etc/sysupgrade.conf'
```

`fw4 check` validates the whole firewall first, and the file is removed if it
fails, so a mistake can't break the firewall. `sysupgrade.conf` keeps both
files through firmware upgrades.

Then, on elevator, make its key and give the router a copy that can run only
the counter script:

```
ROUTER=$(ip -4 route show default | awk '{print $3; exit}')
sudo ssh-keygen -q -t ed25519 -N "" -C elevator-counters -f /root/.ssh/elevator-router
printf 'command="/usr/libexec/elevator-counters",no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty %s\n' "$(sudo cat /root/.ssh/elevator-router.pub)" | ssh root@$ROUTER 'cat >> /etc/dropbear/authorized_keys'
sudo ssh -i /root/.ssh/elevator-router -o StrictHostKeyChecking=accept-new root@$ROUTER uptime | head -2
```

The last line should print `## time`, not the uptime: whatever the key asks
for, the router runs only the counter script.

## Remove

```
ROUTER=$(ip -4 route show default | awk '{print $3; exit}')
ssh root@$ROUTER 'rm /etc/nftables.d/50-elevator-acct.nft /usr/libexec/elevator-counters && fw4 reload'
```

and delete the `elevator-counters` line from `/etc/dropbear/authorized_keys`.
