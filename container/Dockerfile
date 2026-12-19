# syntax=docker/dockerfile:1
# Test container for the Hercules SE / HMC console.
# One image runs any role: "se" (Support Element with Hercules), "hmc", or
# "storage" (a DS8884 storage console: the DASD of the CPCs, one Hercules
# device server per LCU), or "tape" (a TS7760-style tape library console: the
# virtual tape volumes of the CPCs, and its physical library).
# Build from the repository root:
#   docker compose -f container/compose.yaml build

# ---------------------------------------------------------------- Hercules
FROM ubuntu:24.04 AS hercules
ARG HERCULES_REF=master
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      ca-certificates git build-essential autoconf automake libtool libtool-bin libltdl-dev \
      flex gawk m4 zlib1g-dev libbz2-dev cmake \
    && rm -rf /var/lib/apt/lists/*
# Behind a proxy that re-signs HTTPS, pass its CA certificate as the build
# secret "extra_ca" (see README.md); otherwise leave it out.
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then export GIT_SSL_CAINFO=/run/secrets/extra_ca; fi; \
    git clone --depth 1 --branch "$HERCULES_REF" https://github.com/SDL-Hercules-390/hyperion.git /src/hyperion && \
    for p in crypto decNumber SoftFloat telnet; do \
      git clone --depth 1 https://github.com/SDL-Hercules-390/$p.git /src/$p || exit 1; \
    done
# Hercules' "external packages" (crypto, decNumber, SoftFloat, telnet) come
# prebuilt for x86 only, so build them from source: this also works on arm64
# (Apple silicon Macs).  Their build directories must be named <pkg>64.Release.
RUN for p in crypto decNumber SoftFloat telnet; do \
      mkdir -p /build/${p}64.Release && cd /build/${p}64.Release && \
      cmake -D INSTALL_PREFIX=/opt/extpkgs /src/$p >/dev/null && make -j"$(nproc)" && make install || exit 1; \
    done && \
    # configure looks in lib/<arch> on non-x86 machines
    for a in aarch64 arm ppc riscv64 s390x mips sparc; do ln -s . /opt/extpkgs/lib/$a; done
WORKDIR /src/hyperion
# HERC-SE's shared I/O groups: the Shared Device Server listens only on the
# loopback interface (its members on this machine connect through its Unix
# socket); stock Hercules listens on every interface, with no authentication.
RUN sed -i 's/server.sin_addr.s_addr = INADDR_ANY;/server.sin_addr.s_addr = htonl( INADDR_LOOPBACK );/' shared.c && \
    grep -q 'htonl( INADDR_LOOPBACK )' shared.c
# A shared CKD device whose server cannot be reached yet has no control unit,
# and the device query (the console's device status, devlist) would crash.
RUN sed -i 's/^\( *\)dev->ckdcu->name,$/\1dev->ckdcu ? dev->ckdcu->name : "?",/' ckddasd.c && \
    [ "$(grep -c 'dev->ckdcu ? dev->ckdcu->name' ckddasd.c)" -ge 3 ]
# Clients keep the id the server gave them when they reconnect, and a server
# numbers its clients from 1: start a restarted server's ids elsewhere, so a
# partition reconnecting after the server restarts does not take another's.
RUN sed -i 's/^        dev->shrdid += 1;$/        if (!dev->shrdid) dev->shrdid = (time( NULL ) << 4) \& 0xfff0;\n        dev->shrdid += 1;/' shared.c && \
    grep -q 'if (!dev->shrdid) dev->shrdid' shared.c
# HERC-SE's CTC connections: CTCE devices listen for the other end only on the
# loopback interface (the SE connects them, and relays connections between
# CPCs); stock Hercules listens on every interface, with no authentication.
RUN sed -i 's/^    addr.sin_addr.s_addr = htonl( INADDR_ANY );$/    addr.sin_addr.s_addr = htonl( eCTCE_Sok_Use == CTCE_SOK_LIS ? INADDR_LOOPBACK : INADDR_ANY );/' ctcadpt.c && \
    grep -q 'CTCE_SOK_LIS ? INADDR_LOOPBACK' ctcadpt.c
# The console runs as the hercules user, so Hercules' setuid hercifc creates the
# tap of an OSA (LCS, QETH) or CTCI device; a signal while Hercules waits for
# its answer (as during start-up) made it give up ("Error setting TUN/TAP
# mode: Interrupted system call").  Wait again instead.
RUN sed -i 's/^        rc = select (ifd\[1\]+1, &selset, NULL, NULL, &tv);$/        do { FD_ZERO (\&selset); FD_SET (ifd[1], \&selset); rc = select (ifd[1]+1, \&selset, NULL, NULL, \&tv); } while (rc < 0 \&\& errno == EINTR);/' tuntap.c && \
    grep -q 'while (rc < 0 && errno == EINTR)' tuntap.c
# A shared FBA device given as host:port:devnum (another device number on the
# server, as a storage system's FB volumes are) was always refused: the device
# number check expected sscanf to convert nothing.
RUN sed -i 's/sscanf (rmtnum, "%hx%c", \&dev->rmtnum, \&c) != 0)/sscanf (rmtnum, "%hx%c", \&dev->rmtnum, \&c) != 1)/' shared.c && \
    ! grep -q 'sscanf (rmtnum, "%hx%c", &dev->rmtnum, &c) != 0)' shared.c
# Hercules' own build optimizes for the CPU that builds it (-march=native), so
# the image crashed with SIGILL (Hercules ended, rc=-4) on older CPUs, such as
# a GNS3 VM's.  Build for the architecture's baseline instead, so the image
# runs on any x86-64 (or ARM64) machine.  HERCULES_OPTIMIZATION=yes gives
# Hercules' automatic flags back, for an image that runs only where it is built.
ARG HERCULES_OPTIMIZATION="-O3 -fomit-frame-pointer"
RUN ./autogen.sh && ./configure --prefix=/opt/hercules --enable-extpkgs=/opt/extpkgs \
      --enable-optimization="$HERCULES_OPTIMIZATION" && \
    make -j"$(nproc)" && make install

# ------------------------------------------------- test guest (optional)
# The Ubuntu 20.04 s390x netboot installer, ready to Load from a .ins file.
FROM ubuntu:24.04 AS guest
ARG WITH_UBUNTU_GUEST=1
ARG UBUNTU_NETBOOT=http://ports.ubuntu.com/ubuntu-ports/dists/focal/main/installer-s390x/current/legacy-images/generic
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl python3 && rm -rf /var/lib/apt/lists/*
COPY make-ubuntu-ins.py /usr/local/bin/make-ubuntu-ins.py
RUN mkdir -p /opt/guest/ubuntu && if [ "$WITH_UBUNTU_GUEST" = "1" ]; then \
      cd /opt/guest/ubuntu && \
      curl -fsSL -o kernel.ubuntu "$UBUNTU_NETBOOT/kernel.ubuntu" && \
      curl -fsSL -o initrd.ubuntu "$UBUNTU_NETBOOT/initrd.ubuntu" && \
      python3 /usr/local/bin/make-ubuntu-ins.py /opt/guest/ubuntu kernel.ubuntu initrd.ubuntu console=ttysclp0 ; \
    fi

# ------------------------------------------------------------------ runtime
FROM ubuntu:24.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      python3 python3-aiohttp libltdl7 zlib1g libbz2-1.0 tini iputils-ping libarchive-tools iproute2 openssl \
      iptables openssh-client \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/bash hercules \
    && mkdir -p /data && chown hercules:hercules /data
COPY --from=hercules /opt/hercules /opt/hercules
# hercifc configures the tap interfaces of OSA (QETH, LCS) and CTCI devices; it
# must run as root.  It acts only with the NET_ADMIN capability (compose.yaml).
RUN chmod 4755 /opt/hercules/bin/hercifc
COPY --from=guest /opt/guest /opt/guest
COPY --chown=hercules:hercules hmcse /app/hmcse
COPY --chown=hercules:hercules web /app/web
# storage.sh and dscli (the storage console) and tape.sh (the tape library) are
# on the dev branch until it is merged into main: copied when they are there
# (a pattern may match nothing).
COPY --chown=hercules:hercules README.md CHANGES.md se.sh hmc.sh storage.s[h] tape.s[h] dscl[i] make-ubuntu-ins.py /app/
COPY --chown=hercules:hercules container/entrypoint.sh container/autosetup.py /app/container/
# The ESS Copy Services CLI (rsExecuteTask.sh, rsQuery.sh, ... in esscli/ on
# dev): written here so that they are on the PATH and need no esscli/ folder
# in the build context (it is not in main until dev is merged).
RUN mkdir -p /app/esscli && for c in rsExecuteTask rsQuery rsQueryComplete rsList2105s rsPrimeServer rsTestConnection; do \
      printf '#!/bin/sh\n# ESS Copy Services CLI (HERC-SE): %s\nPYTHONPATH=/app exec python3 -m hmcse.storage.esscli %s "$@"\n' "$c" "$c" \
        > /app/esscli/$c.sh && chmod 755 /app/esscli/$c.sh; done && chown -R hercules:hercules /app/esscli
ENV HERCULES_BIN=/opt/hercules/bin/hercules \
    HERCULES_DOCS=/opt/hercules/share/hercules \
    PATH=/opt/hercules/bin:/app/esscli:$PATH \
    PYTHONUNBUFFERED=1
# The entrypoint starts as root to open up /dev/net/tun, then runs as hercules
# (with NET_ADMIN as an ambient capability when the container has it: the SE
# joins shared OSA ports on host bridges with ip, from iproute2).
WORKDIR /app
VOLUME /data
# 6794: the HMC Web Services API (HTTPS); openssl makes its self-signed certificate.
# 9970: the storage console (Storage Management GUI, DSCLI, attachments).
# 9980: the tape library console (Management Interface, TSSC, physical library, attachments).
EXPOSE 9950 9960 6794 9970 9980
ENTRYPOINT ["/usr/bin/tini", "-g", "--", "/app/container/entrypoint.sh"]
CMD ["se"]
