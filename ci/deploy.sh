#!/bin/bash
# W1079 (B1 前置 7): 唯一源码分支 = gfx906/mi50 -- 非主线拒绝构建/装机。
# ci/** 只作证据与短命实验，不得作为构建来源；确需构建传 --allow-non-mainline
# 并在 deploy/PROGRESS.tsv 登记（GOVERNANCE_PLAN P0 项落地）。
_BRANCH=$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo DETACHED)
if [ "$_BRANCH" != "gfx906/mi50" ]; then
  _allow=0
  for _a in "$@"; do [ "$_a" = "--allow-non-mainline" ] && _allow=1; done
  if [ "$_allow" != "1" ]; then
    echo "REFUSE: 唯一源码分支=gfx906/mi50，当前=$_BRANCH。ci/** 只作证据不得构建；确需构建请显式传 --allow-non-mainline 并在 PROGRESS.tsv 登记。" >&2
    exit 1
  fi
  echo "WARN: --allow-non-mainline 已声明（branch=$_BRANCH），须在 PROGRESS.tsv 登记。" >&2
fi
# strata-ci deploy -- put a built engine into production, or explain exactly what it would do.
#
# Default is a DRY RUN.  Nothing is copied, no service is restarted, until --apply.
#
# Order is deliberate: every step that can say "no" runs before anything changes.
#   1 gate        (source + build + live config, ci/gate.py)
#   2 tag         (a deployable commit must carry mi50-*; --allow-untagged overrides)
#   3 identity    (the new binary must actually contain what the source says: symbol + env)
#   4 install     cp -> .new -> mv   (a half-written binary never sits at the live path)
#   5 config      backup, then point exe at the new file
#   6 restart     and wait for /health
#   7 verify      health + weight accounting + VRAM, then write the ledger line
#
# Usage: deploy.sh [--src DIR] [--exe NAME] [--apply] [--allow-untagged] [--timeout S]
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/config.sh"

SRCDIR=$BUILD
# W1377：STRATA_HISTORY 覆盖账本路径，只用于端到端验证 PARTIAL 行（测试缝，不改变默认行为）
[ -n "${STRATA_HISTORY:-}" ] && HISTORY=$STRATA_HISTORY
EXENAME=""
APPLY=0
ALLOW_UNTAGGED=0
while [ $# -gt 0 ]; do
  case "$1" in
    --src) SRCDIR=$2; shift 2 ;;
    --exe) EXENAME=$2; shift 2 ;;
    --apply) APPLY=1; shift ;;
    --allow-untagged) ALLOW_UNTAGGED=1; shift ;;
    --timeout) HEALTH_TIMEOUT=$2; shift 2 ;;
    *) echo "unknown arg: $1"; exit 2 ;;
  esac
done

say() { printf '\n=== %s ===\n' "$*"; }
# W1377/P1633：一旦生产被改过（装件/改 config/重启），失败也必须留一行账本。
# W1376 实测：第一次 --apply 在 6.5/8 因缺 argface.py 停下，那时二进制已换、config 已改、
# 容器已重启，账本却还是上一版 —— 生产与账本脱节，直到下一轮的 prov/1 才被
# "config exe md5 f03ca624 != ledger-last 1eecfa29" 抓出来。发现得太晚。
# 这一行不是"成功"，是"生产已经变了、这一轮没收口"，所以 health/vram 写 -，weights 列写
# PARTIAL@<stage> 与原因；成功行由第 7 步照旧写。
write_partial_row() {
  [ "${APPLY:-0}" = "1" ] || return 0
  [ "${MUTATED:-0}" = "1" ] || return 0
  [ "${PARTIAL_WRITTEN:-0}" = "1" ] && return 0
  PARTIAL_WRITTEN=1
  _cfgmd5=$(md5sum "${CFG:-/dev/null}" 2>/dev/null | cut -d' ' -f1)
  if [ ! -f "${HISTORY:-/dev/null}" ]; then
    printf 'ts\texe\texe_md5\tcfg_md5\tgit_head\ttag\thealth_s\tvram_used\tweights\n' > "${HISTORY:-/dev/null}" 2>/dev/null
  fi
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    "$(date -Is)" "${EXENAME:-?}" "${NEW_MD5:-?}" "${_cfgmd5:-?}" "${HEAD_SHA:-?}" "${TAG:--}" \
    "-" "-" "PARTIAL@${STAGE:-unknown}: $*" >> "${HISTORY:-/dev/null}" 2>/dev/null
  printf 'ledger: partial row written to %s (stage=%s)\n' "${HISTORY:-?}" "${STAGE:-unknown}" >&2
}
fail() { write_partial_row "$*"; printf '\nDEPLOY STOPPED: %s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------- 0 github
# W1029: the gate that counts is the one that runs where the change lands.  GitHub Actions
# must have a completed, successful run for THIS commit; the local round gate is convenience.
say "0/8 github gate"
python3 "$HERE/gh_gate.py" --sha "$(git -C "$REPO" rev-parse HEAD)" --repo-dir "$REPO" \
  || fail "GitHub CI has no green run for HEAD (push it, then: ci/gh_gate.py --wait 300)"
# Secondary, and deliberately non-fatal: the receiving-end receipt from W1028.  It is a
# second pair of eyes, not the record of truth (that is the GitHub run above).
python3 "$HERE/gate_receipt.py" --sha "$(git -C "$REPO" rev-parse HEAD)" \
  || echo "note: no local gate receipt for HEAD (GitHub run is what gates this deploy)"

# ---------------------------------------------------------------- 0.5 preflight
# W1376/P1628 实测：这一次真装机走到 6.5/8 才停 —— 因为 ci/argface.py 从来没被镜像到 166。
# 那时二进制已经换掉、config 已经改过、容器已经重启，账本却还没写：生产与账本脱节两分钟，
# 下一次 prov/1 才把它抓出来（"config exe md5 f03ca624 != ledger-last 1eecfa29"）。
# 装机前把所有后面要调用的 helper 点一遍，缺一个就在**动任何东西之前**停。
say "0.5/8 preflight (helpers this run will call)"
MISSING=""
for f in deploy_gate.py argface.py gate.py engine_paths.py prov_write.sh mirror_check.py evidence_mirror.py; do
  [ -f "$HERE/$f" ] || MISSING="$MISSING $f"
done
[ -z "$MISSING" ] || fail "装机前缺 helper：$MISSING —— 它们不在 $HERE；先同步 ci/ 镜像，否则会在换完件、重启完之后才停"
echo "preflight: 7 helpers present in $HERE"
# W1377/P1632：存在还不够，**得是同一份**。166 上的 gate.py 曾落后 8,040 B（缺 P1561 的
# flag/value 配对），于是两条判据在检出里绿、在部署机上恒红；argface.py 则从来没镜像过。
# 判据不能有两份实现，镜像也不能靠人记得——所以这里直接比整棵 ci/ 树（CRLF 归一后）。
# 缺 mirror_check.py 时退回逐个比 helper，绝不跳过这一步。
if [ -f "$HERE/mirror_check.py" ]; then
  python3 "$HERE/mirror_check.py" --repo "$REPO" --dest "$HERE" --check --quiet \
    || fail "部署机的 ci/ 与检出不一致（上面列出的 DRIFT/MISSING）：同一条判据会有两个答案，先跑 ci/mirror_check.py --sync"
else
  MM=""
  for f in deploy_gate.py argface.py gate.py engine_paths.py prov_write.sh; do
    a=$(tr -d '\r' < "$HERE/$f" | md5sum | cut -d' ' -f1)
    b=$(tr -d '\r' < "$REPO/ci/$f" | md5sum | cut -d' ' -f1)
    [ "$a" = "$b" ] || MM="$MM $f"
  done
  [ -z "$MM" ] || fail "部署机的 ci/ 与检出不一致：$MM（CRLF 归一后仍不同）"
  echo "preflight: helper md5 一致（无 mirror_check.py，逐个比）"
fi
# W1379/P1638：mirror_check 只证明「部署机 == 检出」。检出自己若落后于主线 tip，CLEAN 只是
# 「与旧检出一致」——本轮实测：w1376/repo 停在 d3b3a5034、主线已 9705a2085，mirror_check 照样 CLEAN。
# W1379/P1639：config.sh 曾经是宿主局部的（REPO 在里头），一份整包 scp 就把它盖回了默认值。
# 这里先用两条断言把「$REPO 是主线分支上的检出、且等于 origin tip」钉住，报错才能指向真正的原因。
_PRE_BR=$(git -C "$REPO" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "")
[ "$_PRE_BR" = "gfx906/mi50" ] || fail "config.sh 的 REPO=$REPO 不在 gfx906/mi50（branch=${_PRE_BR:-none}）—— REPO 是宿主局部的：别把仓库里的 config.sh 整份 scp 上来，差异写进 ci/host.local.sh（P1639）"
_PRE_HEAD=$(git -C "$REPO" rev-parse HEAD 2>/dev/null || echo "")
_PRE_TIP=$(git -C "$REPO" ls-remote origin refs/heads/gfx906/mi50 2>/dev/null | awk '{print $1; exit}')
if [ -n "$_PRE_TIP" ] && [ -n "$_PRE_HEAD" ] && [ "$_PRE_TIP" != "$_PRE_HEAD" ]; then
  fail "部署机检出 $REPO 停在 ${_PRE_HEAD:0:12}，而 origin 的 gfx906/mi50 已是 ${_PRE_TIP:0:12} —— mirror_check 的 CLEAN 只证明与旧检出一致；先 git fetch + checkout 再跑"
fi
echo "preflight: checkout ${_PRE_HEAD:0:12} on gfx906/mi50 at origin tip (${_PRE_TIP:0:12})"
# W1378/P1636：账本里被当作「做完了」证据的文件，必须在部署机上真的在（/home/albus/albus）。
# 只在动任何东西之前查一次存在性——比字节的那条腿在写证据的机器（Windows）上跑，
# 因为 166 上没有源件：它能说「这份文件在这」，不能说「它就是当时写的那份字节」。
EV_ROOT=${STRATA_EVIDENCE_ROOT:-/home/albus}
python3 "$HERE/evidence_mirror.py" --ledger "$PROGRESS" --dest-only --dest "$EV_ROOT" --quiet \
  || fail "账本引用的证据件不在 $EV_ROOT 的镜像里（上面列出的 MISSING）：先跑 ci/evidence_mirror.py --sync（在写证据的机器上）"
echo "preflight: ledger-cited evidence present under $EV_ROOT"

# ---------------------------------------------------------------- 1 gate
say "1/7 gate"
# W1349/P1565: at deploy time the binary must be the tree of HEAD, so T3 is strict here; the same
# check is a WARN when nobody is deploying (see gate.py).
python3 "$HERE/gate.py" --repo "$REPO" --build "$BUILD" --config "$CFG" --strict-tree || fail "gate"

# ---------------------------------------------------------------- 2 tag
say "2/7 release tag"
HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
# W1116: anchor the release tag on the sha the binary was built from, not on HEAD.
# `describe --exact-match HEAD` made every CI-only commit look like a provenance failure.
BASELINE=$(python3 - "$REPO" <<'PYEOF'
import io, os, sys
repo = os.path.abspath(sys.argv[1])
cands = [os.environ.get("DEPLOY_POINTER")]
d = repo
for _ in range(4):
    cands.append(os.path.join(d, "deploy", "CANDIDATE_POINTER.tsv"))
    nd = os.path.dirname(d)
    if nd == d:
        break
    d = nd
for c in cands:
    if c and os.path.isfile(c):
        for line in io.open(c, encoding="utf-8-sig"):
            f = line.rstrip("\n").split("\t")
            if len(f) >= 2 and f[0] == "built_from":
                print(f[1].strip())
                raise SystemExit
print("")
PYEOF
)
[ -n "$BASELINE" ] || fail "no RELEASE_BASELINE_SHA: deploy/CANDIDATE_POINTER.tsv 缺 built_from"
# D34: the identity check below hashes $SRCDIR/strata.  If $SRCDIR is not the directory the
# pointer names, that hash is of a DIFFERENT binary -- and r34-2/r35 are both 44,486,144 B,
# so size alone cannot tell them apart.  Refuse instead of printing a confident wrong md5.
PTR_BUILD=$(python3 - "$REPO" <<'PYEOF'
import io, os, sys
repo = os.path.abspath(sys.argv[1])
cands = [os.environ.get("DEPLOY_POINTER")]
d = repo
for _ in range(4):
    cands.append(os.path.join(d, "deploy", "CANDIDATE_POINTER.tsv"))
    nd = os.path.dirname(d)
    if nd == d:
        break
    d = nd
for c in cands:
    if c and os.path.isfile(c):
        for line in io.open(c, encoding="utf-8-sig"):
            f = line.rstrip("\n").split("\t")
            if len(f) >= 2 and f[0] == "build_dir":
                print(f[1].strip())
                raise SystemExit
print("")
PYEOF
)
if [ -n "$PTR_BUILD" ]; then
  # W1376: compare BASENAMES.  The pointer stores a full path (/home/albus/w1322/build_13085)
  # while SRCDIR may be passed either way, so the old comparison refused a build directory the
  # pointer did name -- a false D34 with the same shape as the false D7 of W1375.
  [ "$(basename "$SRCDIR")" = "$(basename "$PTR_BUILD")" ] \
    || fail "SRCDIR=$(basename "$SRCDIR") 与 CANDIDATE_POINTER.build_dir=$PTR_BUILD 不一致：身份检查会哈希到另一个二进制（D34）"
fi
git -C "$REPO" merge-base --is-ancestor "$BASELINE" "$HEAD_SHA" \
  || fail "release baseline ${BASELINE:0:10} is not an ancestor of HEAD ${HEAD_SHA:0:10}"
# W1348/P1564: this was a second, hand-kept copy of "which paths can move the binary" (gate.py had
# the first).  Both were missing `app/`: a commit touching only the Tauri shell and the Node host
# made step 2 refuse a deploy that could not possibly change the engine.  One rule, one file now.
ENGINE_HITS=$(python3 "$HERE/engine_paths.py" --repo "$REPO" --base "$BASELINE" --head "$HEAD_SHA") \
  || fail "engine_paths.py could not read the diff $BASELINE..$HEAD_SHA -- cannot show this change leaves the engine alone"
[ -z "$ENGINE_HITS" ] || fail "engine paths changed between release baseline and HEAD: $(echo "$ENGINE_HITS" | tr '\n' ' ')"
TAG=$(git -C "$REPO" describe --exact-match --match "${TAG_PREFIX}*" "$BASELINE" 2>/dev/null || true)
echo "HEAD    = ${HEAD_SHA:0:10}"
echo "baseline= ${BASELINE:0:10}  (RELEASE_BASELINE_SHA)"
echo "tag     = ${TAG:-<none>}"
BRANCH=$(git -C "$REPO" rev-parse --abbrev-ref HEAD)
echo "branch  = $BRANCH"
if [ -n "$(git -C "$REPO" status --porcelain --untracked-files=no)" ]; then
  echo "WARNING: tracked files are modified -- the binary would not match any commit"
  git -C "$REPO" status --porcelain --untracked-files=no | head -5
fi
if [ -z "$TAG" ] && [ "$ALLOW_UNTAGGED" != "1" ]; then
  fail "release baseline ${BASELINE:0:10} carries no ${TAG_PREFIX}* tag (pass --allow-untagged to override)"
fi

# ---------------------------------------------------------------- 3 identity
say "3/7 new binary identity"
NEW=$SRCDIR/strata
[ -f "$NEW" ] || fail "no binary at $NEW"
NEW_MD5=$(md5sum "$NEW" | cut -d' ' -f1)
NEW_SIZE=$(stat -c%s "$NEW")
SYM=$(nm -C "$NEW" 2>/dev/null | grep -c 'wave_rows_for\|kWaveRows')
ENVS=$(strings -a "$NEW" | grep -c STRATA_MMVQ_WAVE_ROWS)
echo "md5=$NEW_MD5  size=$NEW_SIZE  wave_rows_symbols=$SYM  wave_rows_env_strings=$ENVS"
[ "$SYM" -ge 1 ] || fail "the new binary has no wave_rows symbol -- the R table would be missing"
[ "$ENVS" -ge 1 ] || fail "the new binary has no STRATA_MMVQ_WAVE_ROWS string -- no runtime rollback"
"$NEW" --version 2>&1 | head -1
# P1554: a build directory left over from an older round is not a candidate.  CANDIDATE_POINTER
# sat at r63/build (engine 0.1.62, 2026-11-20) while production ran 0.1.77; step 2 refused that
# only because 20 days of engine paths happen to differ.  Version monotonicity is the direct
# check and does not depend on what was edited in between: an older `strata` must never be
# installed, whatever the tag or diff says.
VERCMP=$(python3 - "$NEW" "$CFG" <<'PY'
import json, re, subprocess, sys
new, cfg = sys.argv[1], sys.argv[2]
out = subprocess.run([new, "--version"], capture_output=True, text=True).stdout
nv = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
cv = re.search(r"strata-(\d+)\.(\d+)\.(\d+)", json.load(open(cfg)).get("exe", ""))
if not nv or not cv:
    print("unknown")
else:
    a = tuple(int(x) for x in nv.groups())
    b = tuple(int(x) for x in cv.groups())
    word = "newer" if a > b else ("same" if a == b else "older")
    print("%s %s -> %s" % (word, ".".join(map(str, a)), ".".join(map(str, b))))
PY
)
case "$VERCMP" in
  newer*) echo "version: $VERCMP" ;;
  same*)  echo "version: 与现役同号 $VERCMP（同一版重新构建，允许）" ;;
  older*) fail "新件版本比现役老（$VERCMP）：这个 build 目录是旧轮的，不是本轮候选（P1554）" ;;
  *)      fail "版本无法判定（$VERCMP）：读不到新件或现役的版本号，不许装" ;;
esac

# ---------------------------------------------------------------- 4 install
if [ -z "$EXENAME" ]; then
  EXENAME=$(python3 - "$CFG" <<'PY'
import json, re, sys
cur = json.load(open(sys.argv[1])).get("exe", "")
m = re.search(r"strata-(\d+\.\d+\.\d+)([a-z])(\.new)?$", cur)
if not m:
    print("strata-next"); raise SystemExit
ver, ch = m.group(1), m.group(2)
print("strata-%s%s" % (ver, chr(ord(ch) + 1)))
PY
)
fi
TARGET=$BIN/$EXENAME
# ---------------------------------------------------------------- 3.5/8 evidence gate
# W1035: 装机必须带 A/B 与数值证据。没有证据 => 不装（判据，不是判断）。
say "3.5/8 evidence gate (A/B + numeric)"
EVID=${EVIDENCE:-$REPO/ci/state/ab/latest.json}
# W1097 D12: this call site passed only 4 arguments, so deploy_gate's D5 (config face) and D6 (evidence
# chain) were both SKIP -- and W1043 makes ANY skip an INCOMPLETE (exit 1), which made every install through
# deploy.sh impossible.  Supply both their evidence instead of relaxing the gate:
#   D5 = the exe-only config delta (base = live config, new = same config pointing at the new exe)
#   D6 = this round's report file, staged by the pipeline as $REPORT before deploy
CFGW=$STATE/cfg_next.json
python3 - "$CFG" "$CFGW" "$EXENAME" <<'PY'
import json, sys
p, q, name = sys.argv[1], sys.argv[2], sys.argv[3]
d = json.load(open(p))
d["exe"] = "/data/bin/" + name
json.dump(d, open(q, "w"), indent=1, ensure_ascii=False)
print("cfg_next exe:", d["exe"])
PY
REPORT_FILE=${REPORT:-$STATE/last_report.md}
# P1550 / D9: the binary must carry the sidecar its build wrote (`<binary>.prov`), and that
# sidecar's based_on must be the baseline we are deploying.  A missing sidecar is a REFUSE, not
# a warning: the whole point is that the engine bytes trace to a commit without asking anyone.
python3 "$HERE/deploy_gate.py" --path "$NEW" --exe "$EXENAME" --ab "$EVID" --live \
  --cfg-base "$CFG" --cfg-new "$CFGW" --reg-ids "" --report "$REPORT_FILE" \
  --based-on "$BASELINE" \
  || fail "deploy gate REFUSE for $EXENAME: no A/B/numeric evidence, or no provenance sidecar (see above); expected at $EVID and $NEW.prov"
say "4/7 install -> $TARGET"
echo "from: $NEW"
if [ -f "$TARGET" ]; then
  T_MD5=$(md5sum "$TARGET" | cut -d' ' -f1)
  echo "existing $EXENAME md5=$T_MD5"
  [ "$T_MD5" = "$NEW_MD5" ] && echo "(same content -- install is a no-op)"
fi
if [ "$APPLY" = "1" ]; then
  # The sidecar lands beside the binary, through .new like the binary itself, so a half-written
  # pair never sits at the live path.  `set -u` and && keep a failed copy from looking installed.
  cp -f "$NEW" "$TARGET.new" && chmod 755 "$TARGET.new" \
    && cp -f "$NEW.prov" "$TARGET.new.prov" \
    && mv -f "$TARGET.new" "$TARGET" && mv -f "$TARGET.new.prov" "$TARGET.prov" \
    || fail "install of $EXENAME (binary + .prov) failed"
  echo "installed: $(md5sum "$TARGET")"
  echo "sidecar  : $TARGET.prov (head=$(sed -n 's/^head=//p' "$TARGET.prov"))"
  MUTATED=1; STAGE="4-install"
  # 测试缝：STRATA_FAIL_AFTER=install 在装件之后立刻走失败路径，用来验证 PARTIAL 账本行真的落地。
  # 今天装的是同 md5，cp+mv 是原子且字节相同，不重启、不改 config，对生产零影响。
  [ "${STRATA_FAIL_AFTER:-}" = "install" ] && fail "STRATA_FAIL_AFTER=install（测试缝：验证 PARTIAL 行）"
else
  echo "[dry-run] cp $NEW $TARGET.new && mv $TARGET.new $TARGET"
  echo "[dry-run] cp $NEW.prov $TARGET.new.prov && mv $TARGET.new.prov $TARGET.prov"
fi

# ---------------------------------------------------------------- 5 config
say "5/7 config"
CUR_EXE=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["exe"])' "$CFG")
echo "current exe: $CUR_EXE"
echo "new     exe: /data/bin/$EXENAME"
if [ "$APPLY" = "1" ]; then
  TS=$(date +%Y%m%d_%H%M%S)
  cp -f "$CFG" "$BACKUPS/$(basename "$CFG").$TS"
  echo "backup -> $BACKUPS/$(basename "$CFG").$TS"
  python3 - "$CFG" "$EXENAME" <<'PY'
import json, sys
p, name = sys.argv[1], sys.argv[2]
d = json.load(open(p))
old = d.get("exe")
d["exe"] = "/data/bin/" + name
json.dump(d, open(p, "w"), indent=2, ensure_ascii=False)
print("exe:", old, "->", d["exe"])
PY
  MUTATED=1; STAGE="5-config"
else
  echo "[dry-run] backup config, set exe = /data/bin/$EXENAME"
fi

# ---------------------------------------------------------------- 6 restart
say "6/7 restart + wait for health"
W_BEFORE=$(grep -a "native projection matrices" "$ELOG" 2>/dev/null | tail -1 | grep -o '[0-9]* native projection matrices, [0-9.]* MiB' || true)
echo "weights before: ${W_BEFORE:-<unknown>}"
T0=$(date +%s)
if [ "$APPLY" = "1" ]; then
  docker restart "$CONTAINER" >/dev/null 2>&1 || fail "docker restart $CONTAINER failed"
  MUTATED=1; STAGE="6-restart"
else
  echo "[dry-run] docker restart $CONTAINER"
  echo
  echo "dry run complete -- nothing changed.  Re-run with --apply."
  exit 0
fi
OK=0
for i in $(seq 1 "$HEALTH_TIMEOUT"); do
  if curl -s --max-time 2 "$HEALTH" >/dev/null 2>&1; then OK=$i; break; fi
  sleep 1
done
[ "$OK" != "0" ] || fail "no health answer within ${HEALTH_TIMEOUT}s"
sleep 6
HEALTH_JSON=$(curl -s --max-time 6 "$HEALTH")
echo "health after ${OK}s: $HEALTH_JSON"

# ---------------------------------------------------------------- 6.5/8 runtime face
# W1328 / P1518: 「config 的 args」不是引擎跑的命令行。drafting:auto 在启动时把 --mtp 摘掉、
# 把 --draft dflash2 --draft-model … --draft-fallback none --mtp-draft-vocab … 加进去，
# 报告只写 config 的 args 就会让人以为 MTP 层在跑。这道门在容器里跑容器自己的
# serve.server.engine_args()，与 /proc/<pid>/cmdline 逐 token 比；不相等就不许说装好了。
say "6.5/8 runtime face (argv == config args + user_args + drafter)"
python3 "$HERE/argface.py" --live "$CONTAINER" --json "$STATE/argface.json" \
  || fail "runtime face: the running argv is not what the config + drafting decide (see above)"

# ---------------------------------------------------------------- 7 verify
say "7/7 verify + ledger"
W_AFTER=$(grep -a "native projection matrices" "$ELOG" 2>/dev/null | tail -1 | grep -o '[0-9]* native projection matrices, [0-9.]* MiB' || true)
VRAM=$(rocm-smi --showmeminfo vram 2>/dev/null | grep -i 'Used' | head -1 | grep -o '[0-9]*$')
CFG_MD5=$(md5sum "$CFG" | cut -d' ' -f1)
echo "weights after : ${W_AFTER:-<unknown>}"
echo "vram used     : ${VRAM:-?} bytes"
echo "cfg md5       : $CFG_MD5"

FAILED=0
case "$HEALTH_JSON" in *'"status": "ok"'*) ;; *) echo "GATE FAIL: health not ok"; FAILED=1 ;; esac
case "$HEALTH_JSON" in *'"loaded": true'*) ;; *) echo "GATE FAIL: model not loaded"; FAILED=1 ;; esac
if [ -n "$W_BEFORE" ] && [ -n "$W_AFTER" ] && [ "$W_BEFORE" != "$W_AFTER" ]; then
  echo "WARNING: weight accounting changed: '$W_BEFORE' -> '$W_AFTER'"
fi

if [ ! -f "$HISTORY" ]; then
  printf 'ts\texe\texe_md5\tcfg_md5\tgit_head\ttag\thealth_s\tvram_used\tweights\n' > "$HISTORY"
fi
printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
  "$(date -Is)" "$EXENAME" "$NEW_MD5" "$CFG_MD5" "$HEAD_SHA" "${TAG:--}" "$OK" "${VRAM:-?}" "${W_AFTER:--}" >> "$HISTORY"
echo "ledger: $HISTORY"
tail -2 "$HISTORY"
[ "$FAILED" = "0" ] || fail "post-deploy gates"
echo
echo "rollback: ci/rollback.sh --exe $CUR_EXE --apply"
