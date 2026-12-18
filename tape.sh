#!/bin/sh
# Start a TS7760-style virtual tape library console (holds the tape volumes of
# the CPCs; Management Interface and attachments on port 9980).
cd "$(dirname "$0")" && exec python3 -m hmcse.tape.server "$@"
