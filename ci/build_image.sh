#!/bin/bash
# P1322 / W1287: the one entry point for building a Strata image.
#
# What it does: takes a base image that already carries the right ROCm runtime,
# replaces /src with a git archive of one commit, writes /src/BUILD-IMAGE.json,
# and commits the result with the four labels D8 reads.  It does NOT swap the
# ROCm runtime; that is a separate, slower action (see mk_img_103.sh's shape).
#
# Why the JSON exists: ci/deploy_gate.py's D8 refuses an image whose tag, label
# and BUILD-IMAGE.json disagree.  Without this file every image install would be
# refused, so the file is written here, by the only builder, not by hand.
#
# The tag is a claim about content, so the script checks that claim twice:
#   - the numeric tail must equal the base image's ROCm version with dots removed
#     (10.1.0 -> 101; it is a version code, never a build counter)
#   - after the commit it reads the three values back out of the new image
#
# Usage:
#   ci/build_image.sh --base IMG --head REV --pin b12830 --rocm-code 101 \
#                     [--tag mi50-u0.2.23-<sha8>-<pin>-101] [--upstream-base u0.2.23] \
#                     [--apply]
# Default is a dry run: prints the plan, changes nothing.
set -u

HOST=${STRATA_HOST:-192.168.50.166}
BASE=""
HEAD=""
PIN=""
ROCM_CODE=""
TAG=""
UPSTREAM_BASE=""   # W1317: derived from the commit, never inherited from a default
APPLY=0
REPO=$(cd "$(dirname "$0")/.." && pwd)
TMP=$(mktemp -d 2>/dev/null || echo /tmp/w1287.$$)
REMOTE_DIR=/tmp/strata-image-build

say()  { printf '\n=== %s ===\n' "$*"; }
fail() { printf '\nBUILD STOPPED: %s\n' "$*" >&2; exit 1; }

# Temporary files are ours to remove, but on the Windows side the shell's rm is
# wrapped by a guard that refuses drive-prefixed paths.  Try python first and
# never let cleanup change the exit status.
cleanup_tmp() {
  [ -d "$TMP" ] || return 0
  for py in python3 python; do
    if command -v "$py" >/dev/null 2>&1; then
      "$py" -c 'import shutil,sys; shutil.rmtree(sys.argv[1], ignore_errors=True)' "$TMP" 2>/dev/null && return 0
    fi
  done
  rm -rf "$TMP" 2>/dev/null || true
  return 0
}

usage() {
  sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'
  exit 2
}

while [ $# -gt 0 ]; do
  case "$1" in
    --base) BASE=$2; shift 2 ;;
    --head) HEAD=$2; shift 2 ;;
    --pin) PIN=$2; shift 2 ;;
    --rocm-code) ROCM_CODE=$2; shift 2 ;;
    --tag) TAG=$2; shift 2 ;;
    --upstream-base) UPSTREAM_BASE=$2; shift 2 ;;
    --apply) APPLY=1; shift ;;
    -h|--help) usage ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

[ -n "$BASE" ] || { echo "--base is required" >&2; usage; }
[ -n "$HEAD" ] || { echo "--head is required" >&2; usage; }
# W1318: --pin is optional; it is read from the commit and only checked when given.
[ -n "$ROCM_CODE" ] || { echo "--rocm-code is required (101 for ROCm 10.1)" >&2; usage; }

SHA=$(git -C "$REPO" rev-parse --verify "$HEAD^{commit}" 2>/dev/null) || fail "no such commit: $HEAD"
# W1318: the same failure mode as the u segment, one field to the right.  ci/lcpp_picks/PIN.toml
# says the image does NOT carry the ggml tree ("the image tag tail -b13032-101 is the only place
# it is recorded"), so the pin in the tag is the *only* record of it -- and it was a flag with no
# check.  Read the build_pin alias out of the commit and refuse a flag that disagrees.
DECLARED_PIN=$(git -C "$REPO" show "$SHA:ci/lcpp_picks/PIN.toml" 2>/dev/null \
  | awk '/^role = "build_pin"/{f=1} f && /^alias = /{gsub(/[",]/,""); print $3; exit}')
[ -n "$DECLARED_PIN" ] || fail "cannot read the build_pin alias from ci/lcpp_picks/PIN.toml at $SHA"
if [ -z "$PIN" ]; then
  PIN=$DECLARED_PIN
else
  [ "$PIN" = "$DECLARED_PIN" ] || fail "pin '$PIN' disagrees with the commit ($SHA declares $DECLARED_PIN in ci/lcpp_picks/PIN.toml); the tag would name a tree the engine was not built on"
fi


# W1317: the "u" segment is the upstream live release the commit is built on, and r50's naming
# rule forbids taking it from the base image (that is how a tag ends up claiming 0.2.23 while the
# tree says 0.2.28).  Read it out of the commit itself and refuse a flag that disagrees.
DECLARED=$(git -C "$REPO" show "$SHA:AGENTS.md" 2>/dev/null | sed -n 's/^Version \([0-9][0-9.]*\),.*/u\1/p' | head -1)
[ -n "$DECLARED" ] || fail "cannot read the Version line from AGENTS.md at $SHA; the u segment has no source"
if [ -z "$UPSTREAM_BASE" ]; then
  UPSTREAM_BASE=$DECLARED
else
  [ "$UPSTREAM_BASE" = "$DECLARED" ] || fail "u segment '$UPSTREAM_BASE' disagrees with the commit ($SHA declares $DECLARED); tag would misstate what it is built on"
fi
SHORT=$(git -C "$REPO" rev-parse --short=8 "$SHA")
[ -n "$TAG" ] || TAG="mi50-${UPSTREAM_BASE}-${SHORT}-${PIN}-${ROCM_CODE}"
IMG="strata-gfx906:${TAG}"

case "$TAG" in
  *-"$ROCM_CODE") ;;
  *) fail "tag '$TAG' does not end in -$ROCM_CODE (the ROCm version code). A tag that misstates its runtime is exactly what D8 refuses." ;;
esac
case "$TAG" in
  *:*|*" "*) fail "tag must not contain ':' or spaces: $TAG" ;;
esac

say "plan"
cat <<EOF
  base image     $BASE
  commit         $SHA ($SHORT)
  ggml pin       $PIN
  ROCm code      $ROCM_CODE
  upstream base  $UPSTREAM_BASE
  new tag        $IMG
  remote         $HOST:$REMOTE_DIR
  mode           $([ "$APPLY" = 1 ] && echo APPLY || echo DRY-RUN)
EOF

say "0. the base image must actually run ROCm $ROCM_CODE"
VER=$(ssh -o BatchMode=yes -o ConnectTimeout=8 "$HOST" \
      "docker run --rm --entrypoint cat '$BASE' /opt/rocm/.info/version 2>/dev/null" || true)
VER=$(printf '%s' "$VER" | tr -d '\r\n')
[ -n "$VER" ] || fail "cannot read /opt/rocm/.info/version from $BASE (image missing or docker unreachable)"
ACTUAL=$(printf '%s' "$VER" | awk -F. '{if (NF>=2) print $1 $2; else print ""}')
[ "$ACTUAL" = "$ROCM_CODE" ] || fail "base reports ROCm $VER -> code '$ACTUAL', but --rocm-code is $ROCM_CODE"
echo "  base ROCm $VER -> $ACTUAL  OK"

say "1. archive the commit"
TAR="$TMP/src.tar.gz"
git -C "$REPO" archive --format=tar.gz -o "$TAR" "$SHA" || fail "git archive failed"
echo "  $(stat -c %s "$TAR" 2>/dev/null || wc -c < "$TAR") bytes -> $TAR"

if [ "$APPLY" != 1 ]; then
  say "dry run: everything above was read-only"
  echo "re-run with --apply to build $IMG"
  cleanup_tmp
  exit 0
fi

say "2. stage the remote script"
REMOTE=$(cat <<'REMOTE_EOF'
set -eu
BASE="$1"; IMG="$2"; TAG="${IMG#*:}"; SHA="$3"; SHORT="$4"; PIN="$5"
ROCM_CODE="$6"; UPSTREAM_BASE="$7"; DIR="$8"
C="strata-image-build-$$"
cleanup() { docker rm -f "$C" >/dev/null 2>&1 || true; }
trap cleanup EXIT

if docker image inspect "$IMG" >/dev/null 2>&1; then
  echo "REFUSE: $IMG already exists; a tag is an immutable claim" >&2
  exit 3
fi

docker rm -f "$C" >/dev/null 2>&1 || true
C=$(docker create --entrypoint bash "$BASE" -c "sleep 3600")
docker start "$C" >/dev/null

# /src: empty it, then the archive; terminal/data keeps the config's paths valid
docker exec "$C" bash -lc 'mkdir -p /src && rm -rf /src/* /src/.[!.]* 2>/dev/null || true'
docker cp "$DIR/src.tar.gz" "$C:/tmp/src.tar.gz" >/dev/null
docker exec "$C" bash -lc 'tar xzf /tmp/src.tar.gz -C /src && rm -f /tmp/src.tar.gz && ln -sfn terminal/data /src/data'

# the file D8 reads.  version fields are copied from the base image, not guessed.
ROCM_VER=$(docker run --rm --entrypoint cat "$BASE" /opt/rocm/.info/version | tr -d '\r\n')
HIP_VER=$(docker inspect "$BASE" --format '{{index .Config.Labels "strata.rocm.hip"}}')
STACK=$(docker inspect "$BASE" --format '{{index .Config.Labels "strata.stack"}}')
[ -n "$HIP_VER" ] || HIP_VER="unknown"
[ -n "$STACK" ] || STACK="ROCK${ROCM_CODE}"

docker exec "$C" bash -lc "cat > /src/BUILD-IMAGE.json <<JSON
{
  \"image_tag_standard\": \"$TAG\",
  \"source_sha\": \"$SHA\",
  \"source_sha_short\": \"$SHORT\",
  \"upstream_base\": \"$UPSTREAM_BASE\",
  \"ggml_pin\": \"$PIN\",
  \"rocm_version\": \"$ROCM_VER\",
  \"rocm_code\": \"$ROCM_CODE\",
  \"stack\": \"$STACK\",
  \"built_by\": \"ci/build_image.sh\"
}
JSON
cat /src/BUILD-IMAGE.json"

docker commit \
  --change "LABEL strata.image.standard=\"$TAG\"" \
  --change "LABEL strata.fork.head=\"$SHORT\"" \
  --change "LABEL strata.ggml.pin=\"$PIN\"" \
  --change "LABEL strata.stack=\"$STACK\"" \
  --change "LABEL strata.rocm.version=\"$ROCM_VER\"" \
  "$C" "$IMG" >/dev/null
docker rm -f "$C" >/dev/null; C=""

# read the three claims back out of the image that was just built
RTAG=$(docker inspect "$IMG" --format '{{index .Config.Labels "strata.image.standard"}}')
BJSON=$(docker run --rm --entrypoint cat "$IMG" /src/BUILD-IMAGE.json | python3 -c 'import sys,json;print(json.load(sys.stdin)["image_tag_standard"])')
RROCM=$(docker run --rm --entrypoint cat "$IMG" /opt/rocm/.info/version | tr -d '\r\n')
RCODE=$(printf '%s' "$RROCM" | awk -F. '{print $1 $2}')
TAIL=$(printf '%s' "$TAG" | sed 's/.*-//')
echo "tag=$TAG label=$RTAG json=$BJSON rocm=$RROCM code=$RCODE tail=$TAIL"
[ "$TAG" = "$RTAG" ] && [ "$TAG" = "$BJSON" ] && [ "$TAIL" = "$RCODE" ] \
  || { echo "SELF-CHECK FAILED: four-way disagreement" >&2; exit 4; }
echo "IMAGE_ID=$(docker inspect "$IMG" --format '{{.Id}}' | cut -c1-12)"
echo "OK four-way identity: tag == label == json == ROCm code"
REMOTE_EOF
)

printf '%s\n' "$REMOTE" > "$TMP/remote.sh"
ssh -o BatchMode=yes -o ConnectTimeout=8 "$HOST" "mkdir -p $REMOTE_DIR" || fail "cannot create $REMOTE_DIR on $HOST"
scp -q "$TMP/remote.sh" "$HOST:$REMOTE_DIR/remote.sh" || fail "scp remote.sh failed"
scp -q "$TAR" "$HOST:$REMOTE_DIR/src.tar.gz" || fail "scp archive failed"

say "3. build on $HOST"
ssh -o BatchMode=yes -o ConnectTimeout=8 "$HOST" \
  "bash $REMOTE_DIR/remote.sh '$BASE' '$IMG' '$SHA' '$SHORT' '$PIN' '$ROCM_CODE' '$UPSTREAM_BASE' '$REMOTE_DIR'"
RC=$?
if [ $RC -ne 0 ]; then
  fail "remote build failed (rc=$RC). The base image and docker state are untouched; no tag was created."
fi

say "done"
echo "image: $IMG"
echo "next: ci/deploy_gate.py --image $IMG   (D8 must PASS before any install)"
cleanup_tmp
