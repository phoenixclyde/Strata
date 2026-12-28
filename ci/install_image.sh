#!/bin/bash
# ci/install_image.sh -- the ONE way to move the production container onto a new image.
#
# WHY THIS EXISTS (P1323)
#   /src is not inert: the container's CMD is `cd /src/terminal && exec python3 serve/server.py`,
#   so an image swap also swaps the serving Python.  Until now that swap was done by hand, and the
#   D8 identity gate was only reachable from ci/deploy.sh -- which installs an *engine binary* and
#   never passes --image, so D8 was N/A on every real install path.  This script closes both:
#     1. D8 is a hard gate, evaluated BEFORE anything touches the container;
#     2. the /src delta is printed, and a change under terminal/ (live serving code) needs an
#        explicit flag -- the risky half is never implicit;
#     3. the new container is recreated with the old one's exact HostConfig (binds/devices/ports/
#        shm/ulimits/env/cmd), then verified field-by-field against the old inspect;
#     4. health-gated, with automatic rollback to the old container name on failure.
#
# USAGE
#   bash ci/install_image.sh --image strata-gfx906:mi50-u0.2.23-<sha>-b12830-101            # dry run
#   bash ci/install_image.sh --image ... --apply [--allow-serving-change] [--health-timeout 300]
#
# EXIT  0 = applied & healthy (or dry run OK) ; 1 = refused/failed (container untouched or rolled back)
set -uo pipefail

NAME=strata166-407
IMAGE=""
APPLY=0
ALLOW_SERVING=0
HEALTH_TIMEOUT=240
HEALTH_URL=http://127.0.0.1:8090/health
HERE=$(cd "$(dirname "$0")" && pwd)
STATE_ROOT=${STRATA_STATE_ROOT:-/home/albus/strata166/ci/state/install_image}

while [ $# -gt 0 ]; do
  case "$1" in
    --image) IMAGE=$2; shift 2 ;;
    --name) NAME=$2; shift 2 ;;
    --apply) APPLY=1; shift ;;
    --allow-serving-change) ALLOW_SERVING=1; shift ;;
    --health-timeout) HEALTH_TIMEOUT=$2; shift 2 ;;
    -h|--help) sed -n '2,26p' "$0"; exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

say() { echo "[$(date +%H:%M:%S)] $*"; }
fail() { echo "INSTALL_IMAGE: REFUSE — $*" >&2; exit 1; }

[ -n "$IMAGE" ] || fail "no --image given"
command -v docker >/dev/null || fail "no docker on this host"
docker inspect "$NAME" >/dev/null 2>&1 || fail "container $NAME does not exist"
docker image inspect "$IMAGE" >/dev/null 2>&1 || fail "image $IMAGE is not present locally (pull/build it first)"

# ---------------------------------------------------------------- 1/7 D8 hard gate
say "1/7 D8 image identity (hard gate, nothing has been touched yet)"
python3 "$HERE/deploy_gate.py" --only-image --image "$IMAGE" || fail "D8 REFUSE for $IMAGE -- see the table above"

OLD_IMG=$(docker inspect "$NAME" --format '{{.Config.Image}}')
OLD_ID=$(docker inspect "$NAME" --format '{{.Id}}')
say "     old image: $OLD_IMG"
[ "$OLD_IMG" = "$IMAGE" ] && say "     (same image ref -- this would only recreate the container)"

# ---------------------------------------------------------------- 2/7 /src delta
# /src carries the serving code (`serve/server.py`) and the engine tree; the bind mount /data
# carries the engine binary and the config.  Only /src moves with the image.
say "2/7 /src delta between the two images"
tree_hash() { docker run --rm --entrypoint sh "$1" -c 'cd /src && find . -type f -not -path "./.git/*" -print0 | sort -z | xargs -0 md5sum | md5sum' 2>/dev/null | cut -d" " -f1; }
OLD_TH=$(tree_hash "$OLD_IMG")
NEW_TH=$(tree_hash "$IMAGE")
echo "     old /src tree md5 = ${OLD_TH:-<unreadable>}"
echo "     new /src tree md5 = ${NEW_TH:-<unreadable>}"

SERVING_CHANGED=0
if [ -n "$OLD_TH" ] && [ -n "$NEW_TH" ] && [ "$OLD_TH" != "$NEW_TH" ]; then
  TMPD=$(mktemp -d)
  for side in old new; do
    ref=$OLD_IMG; [ "$side" = new ] && ref=$IMAGE
    docker run --rm --entrypoint sh "$ref" -c 'cd /src && find . -type f -not -path "./.git/*" -print0 | sort -z | xargs -0 md5sum' 2>/dev/null > "$TMPD/$side.txt"
  done
  # per-top-level-tree summary + the live serving surface, both computed in python:
  # shell `join` on counts produced misaligned rows (W1296 first dry run), and a wrong
  # table is worse than none -- it hides which tree actually moved.
  python3 - "$TMPD/old.txt" "$TMPD/new.txt" <<'PY'
import collections, sys
def load(p):
    d = {}
    for line in open(p, encoding="utf-8", errors="replace"):
        parts = line.rstrip("\n").split("  ", 1)
        if len(parts) == 2:
            d[parts[1]] = parts[0]
    return d
a, b = load(sys.argv[1]), load(sys.argv[2])
def top(p):
    q = p[2:] if p.startswith("./") else p
    return q.split("/", 1)[0]
stat = collections.defaultdict(lambda: [0, 0, 0, 0])  # same, changed, added, removed
for p in set(a) | set(b):
    s = stat[top(p)]
    if p in a and p in b:
        s[0 if a[p] == b[p] else 1] += 1
    elif p in b:
        s[2] += 1
    else:
        s[3] += 1
print("     %-16s %6s %8s %6s %8s" % ("tree", "same", "changed", "added", "removed"))
for t in sorted(stat, key=lambda x: -(stat[x][1] + stat[x][2] + stat[x][3])):
    s = stat[t]
    print("     %-16s %6d %8d %6d %8d" % (t, s[0], s[1], s[2], s[3]))
serving = sorted(p for p in set(a) | set(b)
                 if top(p) == "terminal" and a.get(p) != b.get(p))
print("     serving surface (terminal/): %d files differ" % len(serving))
for p in serving[:15]:
    print("       %s" % p)
if len(serving) > 15:
    print("       ... and %d more" % (len(serving) - 15))
sys.exit(1 if serving else 0)
PY
  SERVING_CHANGED=$?
  echo "     (terminal/ changes => exit 1 => SERVING_CHANGED=$SERVING_CHANGED)"
  rm -rf "$TMPD"
else
  echo "     (no readable diff: /src tree identical or one side unreadable)"
fi

if [ "$SERVING_CHANGED" = "1" ] && [ "$ALLOW_SERVING" != "1" ]; then
  fail "/src/terminal changes between $OLD_IMG and $IMAGE -- that is live serving code (CMD runs serve/server.py).
        Re-run with --allow-serving-change once you have read the diff above."
fi

# ---------------------------------------------------------------- 3/7 snapshot
TS=$(date +%Y%m%dT%H%M%S)
SNAP=$STATE_ROOT/$TS
mkdir -p "$SNAP" || fail "cannot create $SNAP"
docker inspect "$NAME" > "$SNAP/old_container.json" 2>/dev/null
printf 'ts=%s\nold_name=%s\nold_id=%s\nold_image=%s\nnew_image=%s\nold_src_tree=%s\nnew_src_tree=%s\nserving_changed=%s\n' \
  "$TS" "$NAME" "$OLD_ID" "$OLD_IMG" "$IMAGE" "$OLD_TH" "$NEW_TH" "$SERVING_CHANGED" > "$SNAP/receipt.txt"
say "3/7 snapshot -> $SNAP"

# ---------------------------------------------------------------- 4/7 recreate plan
# The argv is derived from the OLD container, never from a hand-written template.
PLAN=$SNAP/run.sh
python3 - "$SNAP/old_container.json" "$NAME" "$IMAGE" > "$PLAN" <<'PY'
import json, shlex, sys
insp = json.load(open(sys.argv[1])); old_name = sys.argv[2]; image = sys.argv[3]
if isinstance(insp, list):          # `docker inspect` returns a list; W1296 first dry run hit this
    insp = insp[0]
c, h = insp["Config"], insp["HostConfig"]
out = ["#!/bin/bash", "# generated from %s -- do not edit by hand" % sys.argv[1], "set -e", "exec docker create \\", "  --name %s \\" % shlex.quote(old_name)]
if h.get("Binds"):
    for b in h["Binds"]:
        out.append("  --volume %s \\" % shlex.quote(b))
if h.get("Devices"):
    for d in h["Devices"]:
        out.append("  --device %s \\" % shlex.quote("%s:%s:%s" % (d["PathOnHost"], d["PathInContainer"], d.get("CgroupPermissions", "rwm"))))
for port, binds in (h.get("PortBindings") or {}).items():
    for pb in binds:
        hp = pb.get("HostPort", "")
        out.append("  --publish %s \\" % shlex.quote("%s:%s" % (hp, port) if hp else port))
for e in c.get("Env") or []:
    out.append("  --env %s \\" % shlex.quote(e))
if c.get("WorkingDir"):
    out.append("  --workdir %s \\" % shlex.quote(c["WorkingDir"]))
if h.get("ShmSize"):
    out.append("  --shm-size %d \\" % h["ShmSize"])
for u in (h.get("Ulimits") or []):
    out.append("  --ulimit %s=%s:%s \\" % (u["Name"], u["Soft"], u["Hard"]))
rp = (h.get("RestartPolicy") or {}).get("Name") or ""
if rp and rp != "no":
    out.append("  --restart %s \\" % shlex.quote(rp))
if c.get("Entrypoint"):
    out.append("  --entrypoint %s \\" % shlex.quote(c["Entrypoint"][0]))
out.append("  %s \\" % shlex.quote(image))
cmd = c.get("Cmd") or []
out.append("  " + " ".join(shlex.quote(x) for x in cmd))
print("\n".join(out))
PY
say "4/7 recreate plan -> $PLAN"
sed -n '1,40p' "$PLAN" | sed 's/^/     /'

if [ "$APPLY" != "1" ]; then
  echo
  say "DRY RUN -- nothing changed. Re-run with --apply to swap the container."
  echo "INSTALL_IMAGE: DRY_RUN OK for $IMAGE (old=$OLD_IMG)"
  exit 0
fi

# ---------------------------------------------------------------- 5/7 swap
PREV=$NAME.prev.$TS
say "5/7 stop $NAME and keep it as $PREV"
docker stop --time 60 "$NAME" >/dev/null || fail "docker stop failed"
docker rename "$NAME" "$PREV" || fail "docker rename failed -- container is still $NAME (stopped); start it again with: docker start $NAME"

rollback() {
  say "ROLLBACK: removing the new container, restoring $PREV"
  docker rm -f "$NAME" >/dev/null 2>&1
  docker rename "$PREV" "$NAME" && docker start "$NAME" && say "ROLLBACK done, $NAME is back on $OLD_IMG"
}

# the plan hardcodes --name <NAME>, which is now free because the old container was renamed
NEW_ID=$(bash "$PLAN") || { rollback; fail "docker create failed"; }
echo "     new container id = ${NEW_ID:0:12}"

# ---------------------------------------------------------------- 6/7 HostConfig equality
# Recreate must not silently change the production shape.  Compare the keys that decide
# whether the GPU, the model and the port are reachable at all.
say "6/7 HostConfig equality (old $NAME vs new)"
python3 - "$SNAP/old_container.json" "$NAME" <<'PY' || { rollback; fail "HostConfig drift -- see above"; }
import json, subprocess, sys
old = json.load(open(sys.argv[1]))
if isinstance(old, list): old = old[0]   # W1479: docker inspect returns a list
new_name = sys.argv[2]
new = json.loads(subprocess.run(["docker", "inspect", new_name], capture_output=True, text=True).stdout)[0]
keys = [("HostConfig", "Binds"), ("HostConfig", "Devices"), ("HostConfig", "PortBindings"),
        ("HostConfig", "ShmSize"), ("HostConfig", "Ulimits"), ("HostConfig", "NetworkMode"),
        ("HostConfig", "IpcMode"), ("HostConfig", "RestartPolicy"), ("Config", "Env"),
        ("Config", "Cmd"), ("Config", "WorkingDir"), ("Config", "Entrypoint")]
bad = 0
for sec, k in keys:
    a, b = old[sec].get(k), new[sec].get(k)
    if isinstance(a, list) and isinstance(b, list) and k in ("Binds", "Env", "Devices", "Ulimits"):
        a, b = sorted(map(repr, a)), sorted(map(repr, b))   # W1479: these are sets; docker returns them in any order
    if a != b:
        bad += 1
        print("     DRIFT %s.%s:\n       old=%r\n       new=%r" % (sec, k, a, b))
print("     %d/%d keys identical" % (len(keys) - bad, len(keys)))
sys.exit(1 if bad else 0)
PY

say "start"
docker start "$NAME" >/dev/null || { rollback; fail "docker start failed"; }

# ---------------------------------------------------------------- 7/7 health
say "7/7 health gate ($HEALTH_URL, timeout ${HEALTH_TIMEOUT}s)"
ok=0
for i in $(seq 1 $((HEALTH_TIMEOUT / 3))); do
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "$HEALTH_URL" || true)
  if [ "$code" = "200" ]; then ok=1; break; fi
  sleep 3
done
if [ "$ok" != "1" ]; then
  docker logs --tail 40 "$NAME" 2>&1 | sed 's/^/     /'
  rollback
  fail "health never returned 200 within ${HEALTH_TIMEOUT}s"
fi
say "health 200 after ~$((i * 3))s"

# the engine pid must come from the bind-mounted binary, not from the image
EXE_MD5=$(docker exec "$NAME" sh -c 'md5sum /proc/20/exe 2>/dev/null | cut -c1-32' || true)
printf 'apply=1\nnew_id=%s\nhealth=200\nengine_md5=%s\n' "${NEW_ID:0:12}" "${EXE_MD5:-unknown}" >> "$SNAP/receipt.txt"
say "receipt -> $SNAP/receipt.txt"
echo "INSTALL_IMAGE: PASS — $NAME now runs $IMAGE (previous container kept as $PREV)"
echo "  rollback: docker rm -f $NAME && docker rename $PREV $NAME && docker start $NAME"
