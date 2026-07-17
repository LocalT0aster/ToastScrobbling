#!/usr/bin/env bash
# Publish the scrobbler image with a DateVer.BuildID tag and refresh :latest.
#
# Tag scheme:  <YYYY.MM.DD>.<N>
#   - <YYYY.MM.DD>  build date (UTC).
#   - <N>          incremental per-day counter: 1 for the first build of the
#                  day, 2 for the next, etc. Sourced from tags already on the
#                  registry, so it never collides and does not track commits
#                  (not every commit is built).
#
# Defaults target localt0aster/discord-lastfm-scrobbler at linux/amd64 (native).
# Override with IMAGE=... or PLATFORMS=...  (PLATFORMS may list multiple values
# to trigger a multi-arch buildx push).
#
# Usage: scripts/publish.sh [--dry-run]
set -euo pipefail

IMAGE="${IMAGE:-localt0aster/discord-lastfm-scrobbler}"
PLATFORMS="${PLATFORMS:-linux/amd64}"
DRY_RUN=0
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=1

# Always build from the repo root regardless of where the script is invoked.
cd "$(dirname "$0")/.."

TODAY="$(date -u +%Y.%m.%d)"

# Gather every existing tag name on the registry, paginating the Hub API.
# Falls back to "no tags" on a missing/private repo so the first build is .1.
names_file="$(mktemp)"
trap 'rm -f "$names_file"' EXIT
url="https://hub.docker.com/v2/repositories/${IMAGE}/tags/?page_size=100"
while [[ -n "${url:-}" && "${url}" != "null" ]]; do
  page="$(curl -fsSL "${url}" || printf '{"results":[],"next":null}')"
  printf '%s' "${page}" | jq -r '.results[].name' >> "${names_file}"
  url="$(printf '%s' "${page}" | jq -r '.next // empty')"
done

# Next incremental build id for today, over names like "<TODAY>.<N>".
next_id="$(jq -R -s -r --arg d "${TODAY}" \
  '[ split("\n")[]
     | select(length > 0)
     | select(test("^" + $d + "\\.[0-9]+$")) ]
   | map(split(".") | last | tonumber)
   | ((max // 0) + 1)' \
  "${names_file}")"

VERSION_TAG="${TODAY}.${next_id}"
VCS_REF="$(git rev-parse --short HEAD)"
BUILD_DATE="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

echo "image:     ${IMAGE}"
echo "tag:       ${VERSION_TAG}  (+ latest)"
echo "platforms: ${PLATFORMS}"
echo "vcs ref:   ${VCS_REF}   built: ${BUILD_DATE}"

if (( DRY_RUN )); then
  echo "(dry-run; not building or pushing)"
  exit 0
fi

DOCKER_BUILDKIT=1 docker build \
  --platform "${PLATFORMS}" \
  --build-arg "VERSION=${VERSION_TAG}" \
  --build-arg "VCS_REF=${VCS_REF}" \
  --build-arg "BUILD_DATE=${BUILD_DATE}" \
  -t "${IMAGE}:${VERSION_TAG}" \
  -t "${IMAGE}:latest" \
  .

docker push "${IMAGE}:${VERSION_TAG}"
docker push "${IMAGE}:latest"

echo "Pushed ${IMAGE}:${VERSION_TAG} and ${IMAGE}:latest"
