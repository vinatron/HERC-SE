#!/bin/sh
# Build and install SDL Hercules Hyperion into /opt/hercules (Debian/Ubuntu).
set -e
sudo apt-get install -y git build-essential autoconf automake libtool libtool-bin libltdl-dev \
     flex gawk m4 zlib1g-dev libbz2-dev
[ -d hyperion ] || git clone --depth 1 https://github.com/SDL-Hercules-390/hyperion.git
cd hyperion
# HERC-SE's shared I/O groups: make the Shared Device Server listen only on
# the loopback interface (members on this machine use its Unix socket); stock
# Hercules listens on every interface, with no authentication.
sed -i 's/server.sin_addr.s_addr = INADDR_ANY;/server.sin_addr.s_addr = htonl( INADDR_LOOPBACK );/' shared.c
grep -q 'htonl( INADDR_LOOPBACK )' shared.c
# A shared CKD device whose server cannot be reached yet has no control unit,
# and the device query (the console's device status, devlist) would crash.
sed -i 's/^\( *\)dev->ckdcu->name,$/\1dev->ckdcu ? dev->ckdcu->name : "?",/' ckddasd.c
[ "$(grep -c 'dev->ckdcu ? dev->ckdcu->name' ckddasd.c)" -ge 3 ]
# Clients keep the id the server gave them when they reconnect, and a server
# numbers its clients from 1: start a restarted server's ids elsewhere, so a
# partition reconnecting after the server restarts does not take another's.
sed -i 's/^        dev->shrdid += 1;$/        if (!dev->shrdid) dev->shrdid = (time( NULL ) << 4) \& 0xfff0;\n        dev->shrdid += 1;/' shared.c
grep -q 'if (!dev->shrdid) dev->shrdid' shared.c
# HERC-SE's CTC connections: make CTCE devices listen for the other end only
# on the loopback interface (the SE connects them, and relays connections
# between CPCs); stock Hercules listens on every interface, with no
# authentication.
sed -i 's/^    addr.sin_addr.s_addr = htonl( INADDR_ANY );$/    addr.sin_addr.s_addr = htonl( eCTCE_Sok_Use == CTCE_SOK_LIS ? INADDR_LOOPBACK : INADDR_ANY );/' ctcadpt.c
grep -q 'CTCE_SOK_LIS ? INADDR_LOOPBACK' ctcadpt.c
# A console that is not root has Hercules' setuid hercifc create the tap of an
# OSA (LCS, QETH) or CTCI device; a signal while Hercules waits for its answer
# (as during start-up) made it give up: "Error setting TUN/TAP mode:
# Interrupted system call".  Wait again instead.
sed -i 's/^        rc = select (ifd\[1\]+1, &selset, NULL, NULL, &tv);$/        do { FD_ZERO (\&selset); FD_SET (ifd[1], \&selset); rc = select (ifd[1]+1, \&selset, NULL, NULL, \&tv); } while (rc < 0 \&\& errno == EINTR);/' tuntap.c
grep -q 'while (rc < 0 && errno == EINTR)' tuntap.c
# A shared FBA device given as host:port:devnum (another device number on
# the server, as a DS8884 storage system's FB volumes are) was always refused:
# the device number check expected sscanf to convert nothing.
sed -i 's/sscanf (rmtnum, "%hx%c", \&dev->rmtnum, \&c) != 0)/sscanf (rmtnum, "%hx%c", \&dev->rmtnum, \&c) != 1)/' shared.c
! grep -q 'sscanf (rmtnum, "%hx%c", &dev->rmtnum, &c) != 0)' shared.c
./autogen.sh
# Portable code: Hyperion's automatic optimization adds -march=native, and a
# build made on one machine (a CI cache, a container image) then stops with
# "Illegal instruction" on a machine with an older processor. No -march: the
# compiler's default target runs on any x86-64 (or ARM64) machine.
./configure --prefix=/opt/hercules --enable-optimization="-O3 -fomit-frame-pointer"     # as container/Dockerfile
make -j"$(nproc)"
sudo make install
/opt/hercules/bin/hercules --help=version || true
