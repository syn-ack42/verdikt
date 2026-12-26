#!/usr/bin/env bash
# Update Verdikt from GitHub (remote "origin", the primary): build, back up, deploy.
#
# - Fast-forward only: stops instead of merging if this checkout has diverged.
# - The image is built while the old version keeps running, so a failed build changes nothing.
# - The app is stopped for the backup, so the SQLite databases are consistent.
# - Only after the new version reports healthy are older backups deleted. The one made
#   for this deploy stays, together with the image that was running before.
set -euo pipefail

cd "$(dirname "$0")"

SERVICE=verdikt
IMAGE=verdikt
DATA=_data
BACKUPS=${VERDIKT_BACKUP_DIR:-$(dirname "$PWD")/verdikt-backups}
HEALTH_TIMEOUT=${VERDIKT_HEALTH_TIMEOUT:-180}
# Names this script creates; cleanup never touches anything else.
STAMP_RE='[0-9]{8}-[0-9]{6}'
# Stamp of the last good state, kept while a deploy is unfinished or has failed.
PENDING=$BACKUPS/.unfinished-deploy

die() { echo "ERROR: $*" >&2; exit 1; }

exec 9< .   # lock on this directory
flock -n 9 || die "another update is already running"

[ -d "$DATA" ] || die "$PWD/$DATA not found"

echo "==> Pulling latest from GitHub..."
git pull --ff-only origin main

echo "==> Mirroring to Forgejo..."
git push forgejo main || echo "WARNING: push to Forgejo failed, continuing" >&2

old_container=$(docker compose ps -aq "$SERVICE")
[ -n "$old_container" ] || die "no existing $SERVICE container; for a first install run: docker compose up --build -d"
old_image=$(docker inspect -f '{{.Image}}' "$old_container")

stamp=$(date +%Y%m%d-%H%M%S)
backup=$BACKUPS/_data-$stamp

mkdir -p "$BACKUPS"
chmod 700 "$BACKUPS"
rm -rf "$BACKUPS"/_data-*.partial   # left over from an interrupted backup
need=$(du -sk "$DATA" | cut -f1)
free=$(df -Pk "$BACKUPS" | awk 'NR==2 {print $4}')
[ "$free" -gt $((need + need / 10)) ] || die "not enough space in $BACKUPS: need ${need} KB, ${free} KB free"

echo "==> Building the new image (the old version keeps running)..."
docker tag "$old_image" "$IMAGE:rollback-$stamp"
docker compose build "$SERVICE"

restart_old() {
    trap - EXIT INT TERM
    echo "ERROR: backup failed, starting the old version again" >&2
    rm -rf "$backup.partial"
    docker compose start "$SERVICE"
    exit 1
}

echo "==> Stopping the app and backing up $DATA to $backup..."
trap restart_old EXIT INT TERM
docker compose stop "$SERVICE"
cp -a --reflink=auto "$DATA" "$backup.partial"
[ "$(find "$DATA" | wc -l)" = "$(find "$backup.partial" | wc -l)" ] || { echo "backup is incomplete" >&2; exit 1; }
mv "$backup.partial" "$backup"
# After a failed deploy, "last good" is the state before that one, not the broken one now.
[ -s "$PENDING" ] || echo "$stamp" > "$PENDING"
trap - EXIT INT TERM
good=$(cat "$PENDING")

rollback_help() {
    cat <<H
To roll back to the version and data from before the deploy:
  cd $PWD
  docker compose down
  mv $DATA $DATA.broken-$stamp
  cp -a $BACKUPS/_data-$1 $DATA
  docker tag $IMAGE:rollback-$1 $IMAGE:latest
  docker compose up -d --no-build
H
}

failed() {
    trap - EXIT INT TERM
    echo "ERROR: deploy failed: $1. All backups were kept." >&2
    docker compose logs --tail 40 "$SERVICE" >&2 || true
    rollback_help "$good" >&2
    exit 1
}

echo "==> Starting the new version..."
trap 'failed interrupted' EXIT INT TERM
docker compose up -d --no-build || failed "could not start the container"

deadline=$((SECONDS + HEALTH_TIMEOUT))
while :; do
    container=$(docker compose ps -aq "$SERVICE")
    status=$(docker inspect -f '{{.State.Health.Status}}' "$container" 2>/dev/null || echo unknown)
    case $status in
        healthy) break ;;
        unhealthy) failed "the new version is unhealthy" ;;
    esac
    [ "$SECONDS" -lt "$deadline" ] || failed "not healthy after ${HEALTH_TIMEOUT}s (status: $status)"
    sleep 2
done
trap - EXIT INT TERM

echo "==> Healthy. Removing older backups..."
is_kept() { [ "$1" = "$stamp" ] || [ "$1" = "$good" ]; }
for dir in "$BACKUPS"/_data-*; do
    s=${dir##*/_data-}
    if [ -d "$dir" ] && [[ $s =~ ^$STAMP_RE$ ]] && ! is_kept "$s"; then
        echo "    $dir"
        rm -rf "$dir" || echo "WARNING: could not remove $dir" >&2
    fi
done
for tag in $(docker images "$IMAGE" --format '{{.Tag}}'); do
    s=${tag#rollback-}
    if [ "$s" != "$tag" ] && [[ $s =~ ^$STAMP_RE$ ]] && ! is_kept "$s"; then
        docker rmi "$IMAGE:$tag" >/dev/null || echo "WARNING: could not remove image $IMAGE:$tag" >&2
    fi
done
rm -f "$PENDING"

echo "==> Done, now running $(git rev-parse --short HEAD). Container status:"
docker compose ps
rollback_help "$good"
