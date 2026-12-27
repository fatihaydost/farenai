#!/bin/sh
# Installs or updates FarenAI on this machine. Safe to run again: settings and data are kept.
set -eu
cd "$(dirname "$0")"

docker compose version >/dev/null 2>&1 || {
    echo "Docker with the Compose plugin is needed: https://docs.docker.com/engine/install/" >&2
    exit 1
}

if [ ! -f .env ]; then
    port="${FAREN_PORT:-8420}"
    password="$(od -An -N12 -tx1 /dev/urandom | tr -d ' \n')"
    (
        umask 077
        cat > .env <<EOF
FAREN_PASSWORD=$password
FAREN_PORT=$port
# The addresses you open in the browser, separated by commas.
FAREN_PUBLIC_URL=http://localhost:$port
EOF
    )
fi

if [ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null || echo 0)" = 1 ] &&
    ! grep -q '^FAREN_APPARMOR=' .env; then
    if [ "$(id -u)" = 0 ]; then as_root=""; else as_root="sudo"; fi
    echo "Adding an AppArmor profile for the rootless engine (/etc/apparmor.d/faren-engine)"
    $as_root install -m 0644 faren-engine.apparmor /etc/apparmor.d/faren-engine
    $as_root apparmor_parser -r /etc/apparmor.d/faren-engine
    echo "FAREN_APPARMOR=faren-engine" >> .env
fi

echo "Starting FarenAI. The first start builds the images and takes several minutes."
docker compose up -d --build --wait app

echo
echo "FarenAI is running: $(sed -n 's/^FAREN_PUBLIC_URL=//p' .env)"
echo "The password is in $(pwd)/.env"
