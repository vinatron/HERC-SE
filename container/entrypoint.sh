#!/bin/sh
# Start the console in this container: "se", "hmc", "storage" or "tape" (or any other
# command, such as /app/dscli).
# Configuration and data live in /data, so they survive restarts.  The console's
# output is also kept in /data/console.log, where autosetup.py finds the
# first-run setup key.
set -e
# Started as root only to let the hercules user open /dev/net/tun (OSA and CTCI
# devices; compose.yaml passes it in), then run everything as hercules.  When
# the container has NET_ADMIN (compose.yaml), the console keeps it as an
# ambient capability: the SE joins the partitions of a shared OSA-Express
# channel on a bridge.  It drops it for the Hercules processes it starts.
if [ "$(id -u)" = 0 ]; then
  if [ -c /dev/net/tun ]; then chgrp hercules /dev/net/tun && chmod 660 /dev/net/tun || true; fi
  bnd=$(awk '/^CapBnd:/ {print $2}' /proc/self/status)
  # GUEST_NAT (compose.yaml: the guests' OSA network, 192.168.200.0/24): their
  # traffic to other networks leaves with the container's address, so an
  # installer in a partition reaches its package mirror
  if [ -n "${GUEST_NAT:-}" ] && [ $(( 0x${bnd:-0} >> 12 & 1 )) = 1 ] && command -v iptables >/dev/null; then
    iptables -t nat -C POSTROUTING -s "$GUEST_NAT" ! -d "$GUEST_NAT" -j MASQUERADE 2>/dev/null \
      || iptables -t nat -A POSTROUTING -s "$GUEST_NAT" ! -d "$GUEST_NAT" -j MASQUERADE \
      || echo "entrypoint: no NAT for $GUEST_NAT (iptables failed)"
  fi
  if [ $(( 0x${bnd:-0} >> 12 & 1 )) = 1 ]; then
    exec setpriv --reuid=hercules --regid=hercules --init-groups --inh-caps=+net_admin --ambient-caps=+net_admin "$0" "$@"
  fi
  exec setpriv --reuid=hercules --regid=hercules --init-groups "$0" "$@"
fi
role="${1:-se}"
case "${TLS:-0}" in 1|yes|true) tls=--tls ;; *) tls= ;; esac
case "$role" in
  se)
    shift || true
    python3 -m hmcse.se_server --port "${PORT:-9950}" --config /data/se_config.json \
         --data /data/se_data --background "${BACKGROUND:-auto}" "$@" 2>&1 | tee -a /data/console.log ;;
  hmc)
    shift || true
    python3 -m hmcse.hmc_server --port "${PORT:-9960}" --config /data/hmc_config.json "$@" 2>&1 | tee -a /data/console.log ;;
  storage)
    shift || true
    if [ ! -d /app/hmcse/storage ]; then
      echo "This image has no storage console: build it from the docker-dev branch (or from docker once dev is merged into main)." | tee -a /data/console.log
      exec sleep infinity
    fi
    # STORAGE_MODEL (ds8884, ess2105, ramac2) is used when the storage system
    # is first set up; a configured one keeps its model
    # TLS=1: HTTPS with a self-signed certificate (made in the data directory)
    python3 -m hmcse.storage.server --port "${PORT:-9970}" --config /data/storage_config.json \
         --data /data/storage_data ${STORAGE_MODEL:+--model "$STORAGE_MODEL"} $tls "$@" 2>&1 | tee -a /data/console.log ;;
  tape)
    shift || true
    if [ ! -d /app/hmcse/tape ]; then
      echo "This image has no tape library console: build it from the docker-dev branch (or from docker once dev is merged into main)." | tee -a /data/console.log
      exec sleep infinity
    fi
    # the TS7760-style tape library: Management Interface (/), service console
    # (/tssc), physical library (/library) and the SEs' attachments
    # TAPE_MODEL (ts7760, vts, 3480) is used when the library is first set up;
    # TLS=1: HTTPS with a self-signed certificate
    python3 -m hmcse.tape.server --port "${PORT:-9980}" --config /data/tape_config.json \
         --data /data/tape_data ${TAPE_MODEL:+--model "$TAPE_MODEL"} $tls "$@" 2>&1 | tee -a /data/console.log ;;
  *)
    exec "$@" ;;
esac
