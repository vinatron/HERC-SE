#!/bin/sh
# ESS Copy Services CLI (HERC-SE): rsQueryComplete
PYTHONPATH="$(cd "$(dirname "$0")/.." && pwd)${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m hmcse.storage.esscli rsQueryComplete "$@"
