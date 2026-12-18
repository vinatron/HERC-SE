#!/bin/sh
# ESS Copy Services CLI (HERC-SE): rsPrimeServer
PYTHONPATH="$(cd "$(dirname "$0")/.." && pwd)${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m hmcse.storage.esscli rsPrimeServer "$@"
