#!/usr/bin/env bash
#
# publish-release.sh — publish one tested release image to GHCR (issue #30).
#
#   scripts/publish-release.sh    (env-driven; no arguments)
#
# Called by the release workflow (.github/workflows/release.yml) after the
# full checks pass, on the native linux/arm64 runner. It owns the
# publication contract of the #12 resolution:
#
# - Build, smoke, and publish the tested image: the linux/arm64 candidate
#   is built with the source revision recorded as an OCI label,
#   smoke-tested with scripts/smoke-image.sh, and pushed under the exact
#   tag — the tested image, never rebuilt for publication.
# - Immutable version tags: if the tag already exists in the registry, its
#   recorded revision must match the revision this run publishes; a
#   mismatch fails the run, a match reuses the published image (no
#   rebuild, no re-push) — so a rerun can repair a failed `latest` update
#   without replacing the version image.
# - The package must be public: GitHub creates GHCR packages private by
#   default, so the run verifies the image pulls anonymously and fails
#   loudly (pointing at the one-time settings fix) while it is private —
#   a green release with an invisible image fails the contract.
# - The `latest` alias: after publication (or reuse), `latest` is pointed
#   at the digest of the numerically highest published stable version
#   whose image records a source revision — the tested-image path; an
#   out-of-band push can never take the alias. On every run, including
#   repairs and backports, and never backwards.
#
# Environment (all required):
#   RELEASE_TAG        the canonical tag to publish, e.g. v1.2.3
#   RELEASE_IMAGE      the GHCR repository, e.g. ghcr.io/spainer/para-dashboard
#   RELEASE_REVISION   the commit the tag points at (the full SHA)
#   RELEASE_TOKEN      a token with write access to RELEASE_IMAGE
#   RELEASE_ACTOR      the registry login user (any nonempty value works
#                      with a valid token; the workflow passes github.actor)
#
# Requirements: docker (with the buildx plugin), curl, jq. The build runs
# for linux/arm64 regardless of host architecture; on a non-ARM64 host the
# build and smoke run under emulation (the workflow's runner is native).

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
GHCR_HOST="ghcr.io"
# The canonical stable tag form (issue #12): vMAJOR.MINOR.PATCH, each
# component a nonnegative decimal integer with no leading zeros except
# zero itself. The workflow's validate job sources this script and applies
# the same rule before publication runs; the alias step below filters the
# registry's tags with it, so only canonical stable versions can ever
# become `latest`.
CANONICAL_TAG_RE='^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$'
# The manifest types the registry may serve (the image is a single-platform
# manifest; the list types cover index/manifest-list shapes defensively).
MANIFEST_ACCEPT='application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json, application/vnd.docker.distribution.manifest.list.v2+json'

CANDIDATE="para-dashboard:candidate"

TOKEN=""
IMAGE_PATH=""
REGISTRY_BASE=""
TOKEN_SERVICE=""
SOURCE_URL=""
DIGEST=""
MANIFEST_EXISTS=0
RECORDED_REVISION=""
PUBLISHED_DIGEST=""
REUSE=0
TMP_DIR=""
MANIFEST_FILE=""

die() { printf 'publish-release: %s\n' "$1" >&2; exit 1; }

# is_canonical_tag TAG — exit 0 when TAG has the canonical stable form.
is_canonical_tag() {
  [ $# -eq 1 ] || return 1
  printf '%s' "$1" | grep -qE "$CANONICAL_TAG_RE"
}

# ---- Preflight ---------------------------------------------------------------------

preflight() {
  local var
  for var in RELEASE_TAG RELEASE_IMAGE RELEASE_REVISION RELEASE_TOKEN RELEASE_ACTOR; do
    [ -n "${!var:-}" ] || die "${var} must be set (the release workflow provides all of them)"
  done
  is_canonical_tag "$RELEASE_TAG" \
    || die "RELEASE_TAG '${RELEASE_TAG}' is not a canonical stable tag (vMAJOR.MINOR.PATCH)"
  case "$RELEASE_IMAGE" in
    ghcr.io/*/*) ;;
    *) die "RELEASE_IMAGE must be a GHCR repository (ghcr.io/owner/name), got '${RELEASE_IMAGE}'" ;;
  esac
  # GHCR repository paths are lowercase; normalize so the registry reads
  # and the docker references always address the same package.
  RELEASE_IMAGE="$(printf '%s' "$RELEASE_IMAGE" | tr '[:upper:]' '[:lower:]')"
  IMAGE_PATH="${RELEASE_IMAGE#ghcr.io/}"
  REGISTRY_BASE="https://${GHCR_HOST}/v2/${IMAGE_PATH}"
  TOKEN_SERVICE="https://${GHCR_HOST}/token"
  SOURCE_URL="https://github.com/${IMAGE_PATH}"

  command -v docker >/dev/null 2>&1 || die "docker is required"
  command -v curl >/dev/null 2>&1 || die "curl is required"
  command -v jq >/dev/null 2>&1 || die "jq is required"

  local arch
  arch="$(uname -m)"
  case "$arch" in
    aarch64 | arm64) printf 'Architecture %s: building the native linux/arm64 candidate.\n' "$arch" ;;
    *) printf 'WARNING: architecture %s — the build and smoke run under emulation; the release workflow builds on the native linux/arm64 runner (issue #30).\n' "$arch" >&2 ;;
  esac
}

# ---- Registry reads ----------------------------------------------------------------

# fetch_token — authenticate against GHCR's token service; TOKEN gets a
# pull+push token for the image repository.
fetch_token() {
  local resp
  resp="$(curl -fsS -u "${RELEASE_ACTOR}:${RELEASE_TOKEN}" \
    "https://${GHCR_HOST}/token?service=${GHCR_HOST}&scope=repository:${IMAGE_PATH}:pull,push")" \
    || die "could not obtain a registry token for ${IMAGE_PATH} (check RELEASE_TOKEN)"
  TOKEN="$(printf '%s' "$resp" | jq -r '.token // .access_token // empty' || true)"
  [ -n "$TOKEN" ] || die "the registry token response carried no token"
}

# manifest_of REF — fetch a manifest by tag or digest: the body lands in
# $MANIFEST_FILE, $DIGEST takes the Docker-Content-Digest, and
# $MANIFEST_EXISTS says whether the reference exists. Returns 1 when the
# reference does not exist (404); dies on transport or HTTP failures.
manifest_of() {
  local ref="$1" hdrs status
  MANIFEST_EXISTS=0
  hdrs="$(mktemp)"
  status="$(curl -sS -o "$MANIFEST_FILE" -D "$hdrs" -w '%{http_code}' \
    -H "Authorization: Bearer ${TOKEN}" \
    -H "Accept: ${MANIFEST_ACCEPT}" \
    "${REGISTRY_BASE}/manifests/${ref}")" \
    || { rm -f "$hdrs"; die "the registry manifest read for '${ref}' failed"; }
  DIGEST="$(sed -n 's/^[Dd]ocker-[Cc]ontent-[Dd]igest:[[:space:]]*//p' "$hdrs" | tr -d '\r' | head -1)"
  rm -f "$hdrs"
  case "$status" in
    200) MANIFEST_EXISTS=1 ;;
    404) return 1 ;;
    *) die "the registry manifest read for '${ref}' returned HTTP ${status}" ;;
  esac
}

# recorded_revision REF — $RECORDED_REVISION takes the manifest's image
# config org.opencontainers.image.revision label; empty when the manifest
# is missing or records no revision. $PUBLISHED_DIGEST takes the manifest
# digest when the manifest exists.
recorded_revision() {
  local config_digest config_json
  RECORDED_REVISION=""
  PUBLISHED_DIGEST=""
  if ! manifest_of "$1"; then
    return 0
  fi
  PUBLISHED_DIGEST="$DIGEST"
  config_digest="$(jq -r '.config.digest // empty' "$MANIFEST_FILE")"
  [ -n "$config_digest" ] || die "the manifest for '$1' carries no image config — an unexpected registry shape"
  # GHCR answers blob reads with a 307 redirect to its blob storage; without
  # -L the body is empty and the revision label reads as ''.
  config_json="$(curl -fsSL -H "Authorization: Bearer ${TOKEN}" \
    "${REGISTRY_BASE}/blobs/${config_digest}")" \
    || die "the registry config blob read for '$1' failed"
  RECORDED_REVISION="$(printf '%s' "$config_json" | jq -r '.config.Labels["org.opencontainers.image.revision"] // empty')"
}

# revision_of_tag TAG — stdout: the source revision recorded in TAG's
# published manifest, empty when the tag is missing or records none. A
# read-only probe for the alias selection: it leaves the caller's state
# globals (PUBLISHED_DIGEST and friends) untouched — only the manifest
# read scratch (DIGEST/MANIFEST_EXISTS) is disturbed, and every caller
# that needs those reads the manifest again.
revision_of_tag() {
  local config_digest config_json
  if ! manifest_of "$1"; then
    return 0
  fi
  config_digest="$(jq -r '.config.digest // empty' "$MANIFEST_FILE")"
  [ -n "$config_digest" ] || return 0
  config_json="$(curl -fsSL -H "Authorization: Bearer ${TOKEN}" \
    "${REGISTRY_BASE}/blobs/${config_digest}" 2>/dev/null)" || return 0
  printf '%s' "$config_json" | jq -r '.config.Labels["org.opencontainers.image.revision"] // empty'
}

# highest_tested_stable_tag — stdin: one tag per line; stdout: the
# numerically highest canonical stable tag whose published manifest records
# a source revision, empty when none does. Numeric order per component:
# v1.10.0 outranks v1.9.0. The workflow's build always records the
# revision (and the reuse check requires it to match), so this selects
# among images that passed the tested-image path; an out-of-band tag
# without the recorded revision can never become `latest`.
highest_tested_stable_tag() {
  local ordered version tag
  # Highest first: keep the canonical stable tags, order them numerically
  # per component (v1.10.0 outranks v1.9.0), then reverse, so the loop
  # below returns the highest tag that records a source revision. The
  # ascending sort is reversed with tac rather than a sort `-r` flag, which
  # keeps the ordering unambiguous. grep exits 1 when nothing matches; under
  # pipefail that would abort the caller — the empty case is handled by the
  # caller's empty-output check.
  ordered="$(
    { grep -E "$CANONICAL_TAG_RE" || true; } |
      sed 's/^v//' | sort -t. -k1,1n -k2,2n -k3,3n | tac
  )"
  while IFS= read -r version; do
    [ -n "$version" ] || continue
    tag="v${version}"
    if [ -n "$(revision_of_tag "$tag")" ]; then
      printf '%s\n' "$tag"
      return 0
    fi
  done <<<"$ordered"
  return 0
}

# list_tags — every tag in the image repository, one per line, following
# the registry's Link pagination.
list_tags() {
  local url="${REGISTRY_BASE}/tags/list" hdrs next resp
  while :; do
    hdrs="$(mktemp)"
    resp="$(curl -sS -D "$hdrs" -H "Authorization: Bearer ${TOKEN}" "$url")" \
      || { rm -f "$hdrs"; die "the registry tags list read failed"; }
    printf '%s\n' "$resp" | jq -r '.tags[]?' \
      || { rm -f "$hdrs"; die "the registry tags list was not valid JSON"; }
    next="$(sed -n 's/^[Ll]ink:[[:space:]]*<\([^>]*\)>.*rel="next".*/\1/p' "$hdrs" | head -1)"
    rm -f "$hdrs"
    [ -n "$next" ] || break
    url="$next"
  done
}

# ---- The publication steps ---------------------------------------------------------

# resolve_published_state — sets REUSE=1 when the tag is already published
# for this exact revision; dies on an immutable-tag conflict (the #12
# contract: reuse only when the recorded source revision matches,
# otherwise fail — never replace a published version image).
resolve_published_state() {
  recorded_revision "$RELEASE_TAG"
  if [ "$MANIFEST_EXISTS" -eq 0 ]; then
    REUSE=0
    printf 'Tag %s is not published yet: building, smoke-testing, and publishing the tested image.\n' \
      "$RELEASE_TAG"
    return 0
  fi
  if [ -z "$RECORDED_REVISION" ]; then
    die "tag ${RELEASE_TAG} is already published but records no source revision; the #12 contract reuses a published tag only when its recorded revision matches — refusing to reuse or replace it"
  fi
  if [ "$RECORDED_REVISION" != "$RELEASE_REVISION" ]; then
    die "tag ${RELEASE_TAG} is already published for revision ${RECORDED_REVISION}, but this run publishes ${RELEASE_REVISION}; published version tags are immutable — refusing to replace it"
  fi
  REUSE=1
  printf 'Tag %s is already published for revision %s: reusing the published image (no rebuild, no re-push); the latest alias is still reconciled below.\n' \
    "$RELEASE_TAG" "$RELEASE_REVISION"
}

build_candidate() {
  printf 'Building the linux/arm64 candidate %s (revision %s)...\n' \
    "$CANDIDATE" "$RELEASE_REVISION"
  docker buildx build \
    --platform linux/arm64 \
    --load \
    --tag "$CANDIDATE" \
    --label "org.opencontainers.image.revision=${RELEASE_REVISION}" \
    --label "org.opencontainers.image.version=${RELEASE_TAG}" \
    --label "org.opencontainers.image.source=${SOURCE_URL}" \
    --label "org.opencontainers.image.title=para-dashboard" \
    "$REPO_ROOT"
}

smoke_candidate() {
  printf 'Smoke-testing the exact candidate (scripts/smoke-image.sh)...\n'
  "$REPO_ROOT/scripts/smoke-image.sh" "$CANDIDATE"
}

registry_login() {
  printf '%s' "$RELEASE_TOKEN" | docker login "$GHCR_HOST" -u "$RELEASE_ACTOR" --password-stdin
}

push_candidate() {
  printf 'Publishing the tested image as %s:%s...\n' "$RELEASE_IMAGE" "$RELEASE_TAG"
  docker tag "$CANDIDATE" "${RELEASE_IMAGE}:${RELEASE_TAG}"
  docker push "${RELEASE_IMAGE}:${RELEASE_TAG}"
}

# verify_published — the registry must now serve the tag with this run's
# revision recorded: the round trip proves the tested image is what the
# tag resolves to.
verify_published() {
  recorded_revision "$RELEASE_TAG"
  [ "$MANIFEST_EXISTS" -eq 1 ] || die "the pushed tag ${RELEASE_TAG} does not resolve in the registry"
  [ "$RECORDED_REVISION" = "$RELEASE_REVISION" ] \
    || die "the published tag records revision '${RECORDED_REVISION}', want ${RELEASE_REVISION}"
  PUBLISHED_DIGEST="$DIGEST"
}

# verify_package_public — the release contract publishes a public package
# (issue #12/#30), but GitHub creates GHCR packages private by default and
# visibility is a one-time manual change in the package settings. A private
# package would make the release green while the image is invisible to
# docker pull, so this fails the run loudly instead of trusting a README
# note. The registry itself is the authority — a public package serves its
# manifest to an anonymous pull, a private one answers 401 — so the gate
# asks exactly what docker pull asks. (The Packages REST API cannot answer
# this: it exposes no repository-scoped package endpoint at all, and the
# first version of this gate queried one that does not exist, so it always
# saw an empty list and failed even a correctly published release.) The
# package link can lag a few seconds after the push — retry briefly.
verify_package_public() {
  local pkg_name="${IMAGE_PATH#*/}" resp token
  # Six short tries: the first push can take a few seconds to link the
  # package into the registry's anonymous reads.
  for _ in 1 2 3 4 5 6; do
    resp="$(curl -fsS "${TOKEN_SERVICE}?service=${GHCR_HOST}&scope=repository:${IMAGE_PATH}:pull" 2>/dev/null)" || resp=""
    token="$(printf '%s' "$resp" | jq -r '.token // .access_token // empty' 2>/dev/null || true)"
    if [ -n "$token" ] &&
      curl -fsS -o /dev/null \
        -H "Authorization: Bearer ${token}" \
        -H "Accept: ${MANIFEST_ACCEPT}" \
        "${REGISTRY_BASE}/manifests/${RELEASE_TAG}" 2>/dev/null; then
      printf 'Package %s is public — the image pulls anonymously.\n' "$pkg_name"
      return 0
    fi
    sleep 5
  done
  die "the GHCR package ${IMAGE_PATH} is not publicly pullable after publication — the release contract publishes a public package. Change the visibility once in the UI: https://github.com/${IMAGE_PATH}/packages -> open ${pkg_name} -> gear icon -> Danger Zone -> Change visibility -> Public, then rerun this release."
}

# copy_manifest SRC DST — copy SRC's manifest verbatim to DST: read the
# bytes and the Content-Type the registry served for SRC, PUT them back
# under DST with the run's push-scoped token. The bytes — and with them
# the digest — are preserved by construction, which is what "latest
# resolves to the tested image's digest" must mean. (docker buildx
# imagetools create is not a verbatim copy: it wraps the source in a
# manifest list even for a single source, so latest would resolve to a
# different digest — the v0.1.0 repair run caught that.)
copy_manifest() {
  local src="$1" dst="$2" hdrs ctype
  hdrs="$(mktemp)"
  curl -fsS -o "$MANIFEST_FILE" -D "$hdrs" \
    -H "Authorization: Bearer ${TOKEN}" \
    -H "Accept: ${MANIFEST_ACCEPT}" \
    "${REGISTRY_BASE}/manifests/${src}" \
    || { rm -f "$hdrs"; die "the manifest read for '${src}' failed"; }
  ctype="$(sed -n 's/^[Cc]ontent-[Tt]ype:[[:space:]]*//p' "$hdrs" | tr -d '\r' | head -1)"
  rm -f "$hdrs"
  [ -n "$ctype" ] || die "the registry reported no Content-Type for the manifest of '${src}'"
  curl -fsS -o /dev/null -X PUT \
    -H "Authorization: Bearer ${TOKEN}" \
    -H "Content-Type: ${ctype}" \
    --data-binary "@${MANIFEST_FILE}" \
    "${REGISTRY_BASE}/manifests/${dst}" \
    || die "the registry rejected copying the manifest of '${src}' to '${dst}'"
}

# update_latest_alias — point `latest` at the numerically highest published
# stable version whose image records a source revision (the tested-image
# path): on every run (publication, reuse, repair, backport), and never at
# a lower one. The retag copies the existing manifest verbatim through the
# registry API — no rebuild, no re-push of the version image, and latest
# resolves to the tested image's digest by construction.
update_latest_alias() {
  local source_tag digest latest_digest
  list_tags >"$TMP_DIR/tags.txt"
  source_tag="$(highest_tested_stable_tag <"$TMP_DIR/tags.txt")"
  [ -n "$source_tag" ] \
    || die "no published stable tag records a source revision — cannot resolve latest"

  manifest_of "$source_tag" >/dev/null \
    || die "the highest tested stable tag ${source_tag} vanished between listing and reading — registry state changed mid-run"
  digest="$DIGEST"

  latest_digest=""
  if manifest_of "latest" >/dev/null; then
    latest_digest="$DIGEST"
  fi
  if [ "$latest_digest" = "$digest" ]; then
    printf 'latest already points at the highest tested stable version %s (%s).\n' "$source_tag" "$digest"
    return 0
  fi

  printf 'Pointing latest at the highest tested stable version %s (%s)...\n' "$source_tag" "$digest"
  copy_manifest "$source_tag" "latest"

  # Verify the alias landed: latest must now resolve to that digest.
  latest_digest=""
  if manifest_of "latest" >/dev/null; then
    latest_digest="$DIGEST"
  fi
  [ "$latest_digest" = "$digest" ] \
    || die "latest resolves to ${latest_digest:-<nothing>}, want ${digest} (${source_tag})"
  printf 'latest -> %s (%s)\n' "$source_tag" "$digest"
}

cleanup() {
  local status=$?
  if [ -n "$TMP_DIR" ]; then
    rm -rf "$TMP_DIR"
  fi
  return "$status"
}
trap cleanup EXIT

main() {
  preflight
  TMP_DIR="$(mktemp -d)"
  MANIFEST_FILE="$TMP_DIR/manifest.json"

  fetch_token
  resolve_published_state

  if [ "$REUSE" -eq 0 ]; then
    build_candidate
    smoke_candidate
    # docker push authenticates through this login. The reuse path — and
    # the alias step, a verbatim registry copy carrying the run's token —
    # need no daemon login.
    registry_login
    push_candidate
    verify_published
  fi

  # The contract publishes a public package; verify before touching the
  # alias so a private package fails the run early, with the fix spelled
  # out, rather than green-with-an-invisible-image.
  verify_package_public

  update_latest_alias

  printf 'Done: %s:%s (%s), revision %s — latest reconciled.\n' \
    "$RELEASE_IMAGE" "$RELEASE_TAG" "$PUBLISHED_DIGEST" "$RELEASE_REVISION"
}

# Guarded so the release workflow's validate job can source the helpers
# (is_canonical_tag) without publishing; executing the script publishes.
if [ "${BASH_SOURCE[0]}" = "${0}" ]; then
  main "$@"
fi
