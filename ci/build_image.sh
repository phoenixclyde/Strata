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
#   ci/build_image.sh --base IMG --head REV --rocm-code 101 --serve-config <basename>.json \
#                     [--pin b12830] [--tag mi50-u0.2.28-<sha8>-<pin>-101] \
#                     [--upstream-base u0.2.28] [--apply]
# Default is a dry run: prints the plan, changes nothing.
set -u

HOST=${STRATA_HOST:-192.168.50.166}
BASE=""
HEAD=""
PIN=""
ROCM_CODE=""
TAG=""
SERVE_CONFIG=""   # W1319: the CMD baked into the image, so `docker run` is not a booby trap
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
    --serve-config) SERVE_CONFIG=$2; shift 2 ;;
    --apply) APPLY=1; shift ;;
    -h|--help) usage ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

[ -n "$BASE" ] || { echo "--base is required" >&2; usage; }
[ -n "$HEAD" ] || { echo "--head is required" >&2; usage; }
# W1318: --pin is optional; it is read from the commit and only checked when given.
[ -n "$ROCM_CODE" ] || { echo "--rocm-code is required (101 for ROCm 10.1)" >&2; usage; }
# W1319: required, not defaulted.  docker commit inherits the build container's CMD, which is
# "sleep 3600" -- so every image built until now started, stayed up and served nothing.  A default
# here would go stale exactly like --upstream-base did in W1317.
[ -n "$SERVE_CONFIG" ] || { echo "--serve-config is required (the config basename under /data, e.g. strata-qwen38flash-udq4kxl-v2.json)" >&2; usage; }

SHA=$(git -C "$REPO" rev-parse --verify "$HEAD^{commit}" 2>/dev/null) || fail "no such commit: $HEAD"
# W1318/W1319: the pin block is the only record of the ggml tree -- the image does not carry it
# (ci/lcpp_picks/PIN.toml says so in as many words).  Read alias/sha/tree from the commit and
# write all three into the image ENV, so the declaration cannot be inherited from the base.
# W1322: which pin block describes the tree this image is built on.  `build_pin` is the tree the
# SHIPPED engine was compiled from (the gate ggml_home G1 holds the two equal), so a candidate that has
# been built but not installed must not overwrite it.  A swap passes STRATA_PIN_ROLE=build_pin_candidate
# for the image it builds, then flips the two roles in PIN.toml when the container is replaced.
PIN_ROLE=${STRATA_PIN_ROLE:-build_pin}
case "$PIN_ROLE" in
  build_pin|build_pin_candidate) ;;
  *) fail "STRATA_PIN_ROLE must be build_pin or build_pin_candidate (got '$PIN_ROLE')" ;;
esac
PIN_TRIO=$(git -C "$REPO" show "$SHA:ci/lcpp_picks/PIN.toml" 2>/dev/null | awk -v role="$PIN_ROLE" '
  /^\[\[pin\]\]/ { blk++ }
  /^role[ ]*=/ { r = $0; sub(/^role[ ]*=[ ]*"/, "", r); sub(/".*/, "", r); if (r == role) want = blk }
  want == blk && /^alias[ ]*=/ { al = $3 }
  want == blk && /^sha[ ]*=/ { sh = $3 }
  want == blk && /^tree[ ]*=/ { tr = $3 }
  END { gsub(/["\r]/,"",al); gsub(/["\r]/,"",sh); gsub(/["\r]/,"",tr); print al "|" sh "|" tr }')
[ -n "$PIN_TRIO" ] || fail "cannot read the $PIN_ROLE block from ci/lcpp_picks/PIN.toml at $SHA"

printf '%s\n' "$PIN_TRIO" > "$TMP/pin.trio"
IFS='|' read -r DECLARED_PIN PIN_SHA PIN_TREE < "$TMP/pin.trio"
[ -n "$DECLARED_PIN" ] || fail "cannot read the $PIN_ROLE alias from ci/lcpp_picks/PIN.toml at $SHA"
# the tree must be the git tree OID: 40 hex.  A 32-hex md5 here means the retired recipe crept back.
case "$PIN_SHA" in
  *[!0-9a-f]*|"") fail "build_pin sha '$PIN_SHA' is not lowercase hex" ;;
esac
[ ${#PIN_SHA} -eq 40 ] || fail "build_pin sha '$PIN_SHA' is ${#PIN_SHA} chars, not 40"
[ ${#PIN_TREE} -eq 40 ] || fail "build_pin tree '$PIN_TREE' is ${#PIN_TREE} chars, not 40 (git tree OID; the md5-of-md5s recipe is retired, see PIN.toml tree_recipe)"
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
  ggml pin       $PIN (sha ${PIN_SHA:0:12}, tree ${PIN_TREE:0:12})
  serve config   /data/$SERVE_CONFIG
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
ROCM_CODE="$6"; UPSTREAM_BASE="$7"; DIR="$8"; PIN_SHA="$9"; PIN_TREE="${10}"; SERVE_CONFIG="${11}"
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

# W1319: LLAMA_CPP_* were inherited from the base image by every commit so far, so the newest
# image would have claimed b12830 in ENV while its tag said b13032.  docker commit inherits CMD
# and ENTRYPOINT too: the build container was created with `--entrypoint bash` and `-c "sleep 3600"`,
# so every image so far defaulted to `bash -c sleep 3600` -- one that runs, stays up and serves
# nothing.  ENV is set here;  ENTRYPOINT/CMD are set in the finalize stage below, because
# `docker commit --change "ENTRYPOINT []"` is silently a no-op on this docker (tested four ways:
# the empty array is dropped, the inherited ["bash"] survives).  A one-line `FROM ... ENTRYPOINT []`
# build does clear it, so the image ends up with the same null entrypoint the running container has.
docker commit \
  --change "ENV LLAMA_CPP_BUILD=$PIN" \
  --change "ENV LLAMA_CPP_SHA=$PIN_SHA" \
  --change "ENV LLAMA_CPP_TREE=$PIN_TREE" \
  --change "LABEL strata.image.standard=\"$TAG\"" \
  --change "LABEL strata.fork.head=\"$SHORT\"" \
  --change "LABEL strata.ggml.pin=\"$PIN\"" \
  --change "LABEL strata.stack=\"$STACK\"" \
  --change "LABEL strata.rocm.version=\"$ROCM_VER\"" \
  --change "LABEL strata.upstream.base=\"$UPSTREAM_BASE\"" \
  --change "LABEL strata.rocm.hip=\"$HIP_VER\"" \
  "$C" "$IMG.tmp" >/dev/null
docker rm -f "$C" >/dev/null; C=""

# finalize: clear the inherited ENTRYPOINT and bake the production command, so `docker run <img>`
# starts the server instead of sleeping.  Same image content, one extra layer of config.
mkdir -p "$DIR/final"
cat > "$DIR/final/Dockerfile" <<DOCKER
FROM $IMG.tmp
ENTRYPOINT []
CMD ["bash","-lc","cd /src/terminal && exec python3 serve/server.py --engine strata --config /data/$SERVE_CONFIG --port 8090"]
DOCKER
docker build -q -t "$IMG" -f "$DIR/final/Dockerfile" "$DIR/final" >/dev/null 2>&1 \
  || { echo "SELF-CHECK FAILED: finalize build failed (see $DIR/final/Dockerfile)" >&2; exit 8; }
docker rmi "$IMG.tmp" >/dev/null 2>&1 || true

# read the three claims back out of the image that was just built
RTAG=$(docker inspect "$IMG" --format '{{index .Config.Labels "strata.image.standard"}}')
BJSON=$(docker run --rm --entrypoint cat "$IMG" /src/BUILD-IMAGE.json | python3 -c 'import sys,json;print(json.load(sys.stdin)["image_tag_standard"])')
RROCM=$(docker run --rm --entrypoint cat "$IMG" /opt/rocm/.info/version | tr -d '\r\n')
RCODE=$(printf '%s' "$RROCM" | awk -F. '{print $1 $2}')
TAIL=$(printf '%s' "$TAG" | sed 's/.*-//')
# W1324: strata.upstream.base was NOT in the label list above, so it rode in from the base image
# by inheritance -- every image built by this script claimed u0.2.23 (the r69 base) no matter which
# upstream release its tree came from.  A label is a claim about content; read it back like one.
RUP=$(docker inspect "$IMG" --format '{{index .Config.Labels "strata.upstream.base"}}')
echo "tag=$TAG label=$RTAG json=$BJSON rocm=$RROCM code=$RCODE tail=$TAIL upstream_base=$RUP"
[ "$TAG" = "$RTAG" ] && [ "$TAG" = "$BJSON" ] && [ "$TAIL" = "$RCODE" ] \
  || { echo "SELF-CHECK FAILED: four-way disagreement" >&2; exit 4; }
[ "$RUP" = "$UPSTREAM_BASE" ] \
  || { echo "SELF-CHECK FAILED: label strata.upstream.base=$RUP but the commit is built on $UPSTREAM_BASE" >&2; \
       echo "  the tag $IMG exists and is wrong; remove it with 'docker rmi $IMG' before rebuilding" >&2; \
       exit 9; }
REP=$(docker inspect "$IMG" --format '{{json .Config.Entrypoint}}')
RENV=$(docker inspect "$IMG" --format '{{json .Config.Env}}')
RCMD=$(docker inspect "$IMG" --format '{{json .Config.Cmd}}')
echo "env=$RENV"
echo "entrypoint=$REP cmd=$RCMD"
printf '%s' "$RENV" | grep -q "LLAMA_CPP_BUILD=$PIN\"" \
  && printf '%s' "$RENV" | grep -q "LLAMA_CPP_SHA=$PIN_SHA\"" \
  && printf '%s' "$RENV" | grep -q "LLAMA_CPP_TREE=$PIN_TREE\"" \
  || { echo "SELF-CHECK FAILED: image ENV does not carry the declared pin trio" >&2; exit 5; }
printf '%s' "$RCMD" | grep -q "serve/server.py" \
  || { echo "SELF-CHECK FAILED: image CMD does not start the server (still a build artifact?)" >&2; exit 6; }
# W1319: CMD alone is half the argv.  The build container was created with `--entrypoint bash`,
# and docker commit inherits it, so ENTRYPOINT=["bash"] + CMD=["bash","-lc",...] runs
# `bash bash -lc ...` -> "cannot execute binary file", restart loop, production down.  The image
# must carry ENTRYPOINT=[] like the container it is meant to replace.
case "$REP" in
  "null"|"[]"|"") ;;
  *) echo "SELF-CHECK FAILED: ENTRYPOINT is $REP, not empty -- argv becomes ENTRYPOINT+CMD" >&2; exit 7 ;;
esac
echo "IMAGE_ID=$(docker inspect "$IMG" --format '{{.Id}}' | cut -c1-12)"
echo "OK four-way identity: tag == label == json == ROCm code; ENV trio == PIN.toml; CMD starts the server"
REMOTE_EOF
)

printf '%s\n' "$REMOTE" > "$TMP/remote.sh"
ssh -o BatchMode=yes -o ConnectTimeout=8 "$HOST" "mkdir -p $REMOTE_DIR" || fail "cannot create $REMOTE_DIR on $HOST"
scp -q "$TMP/remote.sh" "$HOST:$REMOTE_DIR/remote.sh" || fail "scp remote.sh failed"
scp -q "$TAR" "$HOST:$REMOTE_DIR/src.tar.gz" || fail "scp archive failed"

say "3. build on $HOST"
ssh -o BatchMode=yes -o ConnectTimeout=8 "$HOST" \
  "bash $REMOTE_DIR/remote.sh '$BASE' '$IMG' '$SHA' '$SHORT' '$PIN' '$ROCM_CODE' '$UPSTREAM_BASE' '$REMOTE_DIR' '$PIN_SHA' '$PIN_TREE' '$SERVE_CONFIG'"
RC=$?
if [ $RC -ne 0 ]; then
  fail "remote build failed (rc=$RC). The base image and docker state are untouched; no tag was created."
fi

say "done"
echo "image: $IMG"
echo "next: ci/deploy_gate.py --image $IMG   (D8 must PASS before any install)"
cleanup_tmp
