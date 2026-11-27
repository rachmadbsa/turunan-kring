#!/bin/bash
# Backup harian database & bukti, simpan 14 hari terakhir.
set -euo pipefail
APP=/opt/turunan-kring
DEST=/var/backups/turunan-kring
STAMP=$(date +%Y%m%d-%H%M)
mkdir -p "$DEST"
sqlite3 "$APP/kas.db" ".backup '$DEST/kas-$STAMP.db'"
tar -czf "$DEST/uploads-$STAMP.tar.gz" -C "$APP" uploads
find "$DEST" -type f -mtime +14 -delete
