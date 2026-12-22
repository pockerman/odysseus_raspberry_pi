#!/usr/bin/env bash
# Deploy the Odysseus web server to the Raspberry Pi with pyinfra
# (runs deploy/deploy_web_server.py: code, dependencies, systemd service).
#
# Usage:
#   ./deploy.sh <pi-host> <pi-user> [pyinfra options]
#   ./deploy.sh 192.168.1.42 pi              # deploy, asking before changes are made
#   ./deploy.sh 192.168.1.42 pi --dry        # show what would change, change nothing
#   ./deploy.sh 192.168.1.42 pi -y           # deploy without asking
#   ./deploy.sh 192.168.1.42 pi --use-sudo-password   # if sudo on the Pi asks for a password
#
# The host and user can also come from ODYSSEUS_PI_HOST and ODYSSEUS_PI_USER;
# then leave both arguments out. Other settings (ODYSSEUS_WEB_PORT,
# ODYSSEUS_REMOTE_DIR, ...) are read from the environment by
# deploy/deploy_web_server.py; see its docstring.

set -euo pipefail

usage() {
    sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
    usage
    exit 0
fi

# Take host and user from the arguments unless the first one is a pyinfra option.
if [[ $# -ge 2 && "${1}" != -* && "${2}" != -* ]]; then
    ODYSSEUS_PI_HOST="$1"
    ODYSSEUS_PI_USER="$2"
    shift 2
fi

if [[ -z "${ODYSSEUS_PI_HOST:-}" || -z "${ODYSSEUS_PI_USER:-}" ]]; then
    echo "error: give the Pi's host and SSH user, e.g. ./deploy.sh 192.168.1.42 pi" >&2
    echo "       (or set ODYSSEUS_PI_HOST and ODYSSEUS_PI_USER)" >&2
    exit 1
fi

if ! command -v uv >/dev/null 2>&1; then
    echo "error: uv is not installed; see https://docs.astral.sh/uv/" >&2
    exit 1
fi

# pyinfra resolves local paths relative to the current directory.
cd "$(dirname "$(readlink -f "$0")")"

export ODYSSEUS_PI_HOST ODYSSEUS_PI_USER

echo "Deploying the web server to ${ODYSSEUS_PI_USER}@${ODYSSEUS_PI_HOST}"
exec uv run pyinfra "$@" inventory.py deploy/deploy_web_server.py
