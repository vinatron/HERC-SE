#!/bin/sh
# ESS Copy Services CLI (HERC-SE): rsTestConnection
PYTHONPATH="$(cd "$(dirname "$0")/.." && pwd)${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m hmcse.storage.esscli rsTestConnection "$@"
