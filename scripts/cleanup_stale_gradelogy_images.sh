#!/usr/bin/env bash
# One-time, conservative cleanup for the GradeLogy branch deployment host.
# This script never removes containers, volumes, databases, uploads, or data dirs.
set -euo pipefail

APPLY=0
PRUNE_BUILD_CACHE=0
PRUNE_OLD_UNUSED_IMAGES=0

usage() {
  cat <<'EOF'
Usage: cleanup_stale_gradelogy_images.sh [--apply] [--prune-build-cache] [--prune-old-unused-images]

Default is a dry run. --apply removes only unused images tagged gradelogy-branch
or gradelogy-latex-worker-branch. Images referenced by any existing container
are always kept.

--prune-build-cache          Also removes BuildKit cache unused for 7+ days.
                             This cache is shared by all builds on this Docker host.
--prune-old-unused-images    Also prunes all Docker images unused for 7+ days,
                             including images belonging to other projects.
                             Use only when that broader cleanup is intended.

No option removes containers, volumes, or application data.
EOF
}

for argument in "$@"; do
  case "$argument" in
    --apply) APPLY=1 ;;
    --prune-build-cache) PRUNE_BUILD_CACHE=1 ;;
    --prune-old-unused-images) PRUNE_OLD_UNUSED_IMAGES=1 ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done

if ! command -v docker >/dev/null 2>&1; then
  echo "docker CLI was not found; nothing changed." >&2
  exit 127
fi

echo "Docker usage before cleanup:"
docker system df

declare -A TARGET_IDS=()
declare -A OTHER_TAGS=()
declare -A CONTAINER_IDS=()

while read -r container_id; do
  [[ -n "$container_id" ]] || continue
  image_id="$(docker inspect --format '{{.Image}}' "$container_id")"
  [[ -n "$image_id" ]] && CONTAINER_IDS["$image_id"]=1
done < <(docker container ls --all --quiet)

while read -r image_id reference; do
  [[ -n "${image_id:-}" && -n "${reference:-}" ]] || continue
  repository="${reference%:*}"
  case "$repository" in
    gradelogy-branch|gradelogy-latex-worker-branch)
      TARGET_IDS["$image_id"]=1
      ;;
    '<none>')
      ;;
    *)
      OTHER_TAGS["$image_id"]=1
      ;;
  esac
done < <(docker image ls --all --no-trunc --format '{{.ID}} {{.Repository}}:{{.Tag}}')

REMOVE_IDS=()
for image_id in "${!TARGET_IDS[@]}"; do
  if [[ -n "${CONTAINER_IDS[$image_id]+present}" ]]; then
    echo "KEEP (referenced by a container): $image_id"
  elif [[ -n "${OTHER_TAGS[$image_id]+present}" ]]; then
    echo "KEEP (also has a non-GradeLogy tag): $image_id"
  else
    echo "REMOVE stale GradeLogy branch image: $image_id"
    REMOVE_IDS+=("$image_id")
  fi
done

if [[ "$APPLY" -ne 1 ]]; then
  echo "Dry run only. Add --apply to remove the listed branch images."
  if [[ "$PRUNE_BUILD_CACHE" -eq 1 || "$PRUNE_OLD_UNUSED_IMAGES" -eq 1 ]]; then
    echo "The requested global prune options will also require --apply."
  fi
  exit 0
fi

for image_id in "${REMOVE_IDS[@]}"; do
  docker image rm "$image_id"
done

if [[ "$PRUNE_BUILD_CACHE" -eq 1 ]]; then
  echo "Pruning BuildKit cache unused for at least 7 days (all projects on this host)."
  docker builder prune --force --filter 'until=168h'
fi

if [[ "$PRUNE_OLD_UNUSED_IMAGES" -eq 1 ]]; then
  echo "Pruning images unused for at least 7 days (all projects on this host)."
  docker image prune --all --force --filter 'until=168h'
fi

echo "Docker usage after cleanup:"
docker system df
