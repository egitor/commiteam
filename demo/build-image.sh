#!/usr/bin/env bash
# Build the sandbox image for one agent: its pinned vendor image, Python and the packages
# from uv.lock of the project. Only this build has access to the download hosts, the
# agents work without them. Run it on the host again after a change of that uv.lock, of
# the kit or of this file. It is made for a Python project with uv: for another one,
# change PYTHON, DOWNLOAD and the commands of the build.
# Usage: build-image.sh claude|codex [branch]
set -euo pipefail
cd "$(dirname "$0")"

AGENT=${1:-}
case $AGENT in
    claude|codex) ;;
    *) echo "Usage: $0 claude|codex [branch]" >&2; exit 2 ;;
esac
BRANCH=${2:-main}
# The lines of this agent in "sandboxes".
ENTRY=$(sed -n "/^  $AGENT:/,/^  [a-z]/p" config.yaml)
SOURCE=$(sed -n 's/^repo: //p' config.yaml)
SOURCE=${SOURCE/#\~/$HOME}
KIT=$(sed -n 's/^    kit: //p' <<< "$ENTRY")
DENY=$(sed -n 's/^      - //p' <<< "$ENTRY" | paste -sd, -)
CHECK=$(sed -n 's/^  check_command: //p' config.yaml)
# The Python version of your project.
PYTHON=3.15.2
# PyPI for the packages, the other hosts for Python.
DOWNLOAD=pypi.org:443,files.pythonhosted.org:443,releases.astral.sh:443,github.com:443,release-assets.githubusercontent.com:443
# A deny rule is stronger than an allow rule, so the build must not deny these hosts.
BUILD_DENY=$(tr , '\n' <<< "$DENY" | grep -vxF "$(tr , '\n' <<< "$DOWNLOAD")" | paste -sd, -)
BUILD=commiteam-image-build
TEST=commiteam-image-test

# A clean clone: the sandbox can read every file in the folder that it gets.
REPO=$(cd "$(mktemp -d "${TMPDIR:-/tmp}/commiteam-image.XXXXXX")" && pwd -P)
current=
# First the sandbox, then the clone. set +e: a failed step must not stop the next one.
trap 'set +e; [ -z "$current" ] || sbx --no-input rm --force "$current"; rm -rf -- "$REPO"' EXIT
git clone --quiet --no-hardlinks --branch "$BRANCH" "$SOURCE" "$REPO"
TAG="commiteam-sandbox:$({ cat "$REPO/uv.lock" build-image.sh; echo "$KIT"; } | shasum -a 256 | cut -c1-12)"

create() {
    local name=$1 deny=$2; shift 2
    sbx --no-input create --clone --name "$name" --memory 4g --cpus 4 --skills off \
        --static-mcp none --deny-network "$deny" --no-progress "$@" "$KIT" "$REPO"
}
box() { sbx --no-input exec "$1" bash -c "$2" < /dev/null; }

[ -z "$(sbx ls -q)" ] || { echo "Remove other sandboxes first: $(sbx ls -q)"; exit 1; }

echo "== Build $TAG"
current=$BUILD
create "$BUILD" "$BUILD_DENY"
sbx --no-input policy allow network --sandbox "$BUILD" "$DOWNLOAD"
box "$BUILD" "set -e
    uv python install $PYTHON
    uv sync --locked
    mkdir -p ~/.config/uv
    printf 'offline = true\nlink-mode = \"copy\"\n' > ~/.config/uv/uv.toml"
# sbx saves only a stopped sandbox.
sbx --no-input stop "$BUILD"
sbx --no-input template save "$BUILD" "$TAG"
sbx --no-input rm --force "$BUILD"

echo "== Test in a new sandbox without access to the download hosts"
current=$TEST
create "$TEST" "$DENY" --pull never --template "$TAG"
for host in pypi.org github.com; do
    if box "$TEST" "curl -sf -m 10 -o /dev/null https://$host"; then
        echo "$host must be closed, but it is open."; exit 1
    fi
done
box "$TEST" "$CHECK"

echo "== Ready: $TAG"
grep -q "^    image: $TAG\$" <<< "$ENTRY" ||
    echo "Now set this image for $AGENT in config.yaml."
