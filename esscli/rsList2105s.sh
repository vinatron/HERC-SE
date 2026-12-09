#!/bin/sh
# ESS Copy Services CLI (HERC-SE): rsList2105s
PYTHONPATH="$(cd "$(dirname "$0")/.." && pwd)${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m hmcse.storage.esscli rsList2105s "$@"
