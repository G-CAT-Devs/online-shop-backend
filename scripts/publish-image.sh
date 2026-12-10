#!/usr/bin/env bash
# =============================================================================
# GCAT Shop Backend — build and publish the deployment image without Actions
#
#   scripts/publish-image.sh [--tag <tag>] [--target ghcr|local|none]
#                            [--save <path>] [--no-cache] [--print-only]
#
# What .github/workflows/publish-image.yml did:
#   build the image from ./Dockerfile and push it to
#   ghcr.io/g-cat-devs/online-shop-backend:<commit sha>
#
# GitHub Actions is blocked by billing. Pushing a container to GHCR does not
# spend Actions minutes, so running this from any machine that has Docker and a
# token reproduces the workflow exactly.
#
# Targets
#   ghcr   (default) push to ghcr.io — needs GHCR_USER + GHCR_TOKEN
#   local  push to a registry on this host (e.g. registry:2 on :5000)
#   none   build only; useful with --save to carry the image to the server
#
# The tag printed at the end is the value to put in infra/versions.yaml.
#
# Exit codes: 0 ok · 2 usage · 1 build/push failed
# =============================================================================
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

IMAGE_NAME="${IMAGE_NAME:-ghcr.io/g-cat-devs/online-shop-backend}"
TARGET="${IMAGE_TARGET:-ghcr}"
TAG=""
SAVE_PATH=""
NO_CACHE=""
PRINT_ONLY=false
LOCAL_REGISTRY="${LOCAL_REGISTRY:-registry.local:5000}"

while [ $# -gt 0 ]; do
    case "$1" in
        --tag)        TAG="${2:-}"; shift 2 ;;
        --tag=*)      TAG="${1#--tag=}"; shift ;;
        --target)     TARGET="${2:-}"; shift 2 ;;
        --target=*)   TARGET="${1#--target=}"; shift ;;
        --save)       SAVE_PATH="${2:-}"; shift 2 ;;
        --no-cache)   NO_CACHE="--no-cache"; shift ;;
        --print-only) PRINT_ONLY=true; shift ;;
        -h|--help)    sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "publish-image: unknown argument: $1" >&2; exit 2 ;;
    esac
done

step() { printf '\n[%s] %s\n' "$1" "$2"; }
fail() { printf '\npublish-image: FAILED — %s\n' "$1" >&2; exit 1; }

# --- tag ---------------------------------------------------------------------
if [ -z "$TAG" ]; then
    TAG="$(git rev-parse HEAD 2>/dev/null || echo "")"
    [ -n "$TAG" ] || fail "no --tag given and not inside a git checkout"
fi

case "$TAG" in
    latest|UNRELEASED|null)
        fail "'$TAG' is not a deployable tag — infra refuses placeholders" ;;
esac

IMAGE_REF="$IMAGE_NAME:$TAG"

step 1/5 "plan"
echo "  image : $IMAGE_REF"
echo "  target: $TARGET"
echo "  commit: $(git rev-parse --short HEAD 2>/dev/null || echo n/a)"
echo "  branch: $(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo n/a)"

if [ "$TARGET" = "ghcr" ]; then
    PUSH_REF="$IMAGE_REF"
elif [ "$TARGET" = "local" ]; then
    PUSH_REF="$LOCAL_REGISTRY/g-cat-devs/online-shop-backend:$TAG"
elif [ "$TARGET" = "none" ]; then
    PUSH_REF=""
else
    fail "unknown --target '$TARGET' (ghcr|local|none)"
fi

if [ "$PRINT_ONLY" = true ]; then
    step 2/5 "--print-only: nothing built"
    echo
    echo "add this to infra/versions.yaml:"
    echo "  shop_backend: \"$TAG\""
    exit 0
fi

# --- login -------------------------------------------------------------------
if [ "$TARGET" = "ghcr" ]; then
    step 2/5 "docker login to ghcr.io"
    USER_="${GHCR_USER:-${GITHUB_ACTOR:-}}"
    TOKEN="${GHCR_TOKEN:-${GITHUB_TOKEN:-${CR_PAT:-}}}"
    if [ -z "$USER_" ] || [ -z "$TOKEN" ]; then
        fail "ghcr needs GHCR_USER and GHCR_TOKEN (a PAT with write:packages)"
    fi
    printf '%s' "$TOKEN" | docker login ghcr.io -u "$USER_" --password-stdin >/dev/null \
        || fail "ghcr login"
    echo "  logged in as $USER_"
elif [ "$TARGET" = "local" ]; then
    step 2/5 "local registry ${LOCAL_REGISTRY}"
    if ! curl -fsS -o /dev/null --max-time 5 "http://${LOCAL_REGISTRY}/v2/" 2>/dev/null; then
        fail "no registry answering at http://${LOCAL_REGISTRY}/v2/"
    fi
    echo "  registry reachable"
else
    step 2/5 "no registry (target none)"
fi

# --- build -------------------------------------------------------------------
step 3/5 "docker build"
docker build $NO_CACHE -t "$IMAGE_REF" -f ./Dockerfile . || fail "docker build"
if [ -n "$PUSH_REF" ] && [ "$PUSH_REF" != "$IMAGE_REF" ]; then
    docker tag "$IMAGE_REF" "$PUSH_REF"
fi
echo "  built $IMAGE_REF"

# --- push --------------------------------------------------------------------
if [ -n "$PUSH_REF" ]; then
    step 4/5 "docker push $PUSH_REF"
    docker push "$PUSH_REF" || fail "docker push"
    DIGEST="$(docker inspect --format '{{index .RepoDigests 0}}' "$PUSH_REF" 2>/dev/null || echo "")"
    [ -n "$DIGEST" ] && echo "  $DIGEST"
else
    step 4/5 "push skipped"
fi

# --- save --------------------------------------------------------------------
if [ -n "$SAVE_PATH" ]; then
    step 5/5 "docker save -> $SAVE_PATH"
    mkdir -p "$(dirname "$SAVE_PATH")"
    docker save "$IMAGE_REF" | gzip >"$SAVE_PATH" || fail "docker save"
    echo "  $(du -h "$SAVE_PATH" | cut -f1)  $SAVE_PATH"
    echo "  load on the server with: gunzip -c $SAVE_PATH | docker load"
else
    step 5/5 "no --save requested"
fi

printf '\nadd this to infra/versions.yaml:\n  shop_backend: "%s"\n' "$TAG"
printf '\nthen deploy with:\n  scripts/agent-action.sh run deploy-app --var app=shop-backend --yes\n'
