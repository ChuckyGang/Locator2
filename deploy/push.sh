#!/bin/sh
# Copy the working tree to a server and restart the services.
# Usage: deploy/push.sh user@host
set -e
[ -n "$1" ] || { echo "usage: $0 user@host" >&2; exit 1; }
cd "$(dirname "$0")/.."
rsync -a --delete --rsync-path="sudo rsync" --chown=root:root \
      --exclude .git --exclude .venv --exclude __pycache__ --exclude data --exclude var \
      ./ "$1":/opt/locator2/
ssh "$1" 'sudo /opt/locator2/.venv/bin/pip -q install -r /opt/locator2/requirements.txt &&
          sudo cp /opt/locator2/deploy/locator2-*.service /etc/systemd/system/ &&
          sudo systemctl daemon-reload &&
          sudo systemctl restart locator2-public locator2-admin'
