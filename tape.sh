#!/bin/sh
# Start a virtual tape library console: a TS7760, or with --model vts / 3480 an
# IBM 3494 VTS or a manual 3480 subsystem (holds the tape volumes of
# the CPCs; Management Interface and attachments on port 9980).
cd "$(dirname "$0")" && exec python3 -m hmcse.tape.server "$@"
