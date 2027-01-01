#!/bin/bash
# Keeps the last 7 backups. Restore: see README.md.
set -euo pipefail
cd /var/lib/fall-backup
new="fall-$(date -u +%Y%m%dT%H%M%SZ).dump"
pg_dump --format=custom --file="$new.part" fall
mv "$new.part" "$new"
ls -1 fall-*.dump | head -n -7 | xargs -r rm --
