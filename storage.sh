#!/bin/sh
# Start a DS8884 storage console (holds the DASD of the CPCs; Storage Management
# GUI and DSCLI on port 9970).
cd "$(dirname "$0")" && exec python3 -m hmcse.storage.server "$@"
