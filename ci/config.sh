#!/bin/bash
# [Strata/gfx906] Single place for every path and name the pipeline uses.
# Nothing else in ci/ may hardcode these -- that is how the old one-off scripts drifted.

# --- repo / build ---------------------------------------------------------------
# W1379/P1639: host-local values live in ci/host.local.sh (untracked, never mirrored), sourced at
# the end of this file.  REPO used to be a plain value here, which is why mirror_check had to
# allowlist config.sh -- and a bulk `scp ci/*` then overwrote 166's REPO (w1376/repo) back to this
# default, so the dry-run asked GitHub about pr/strata-fork's HEAD at 0/8.  From now on this file
# is byte-identical on both hosts and the host difference is one visible line in host.local.sh.
# W1406/P1584: 166 上每个路径是什么身份（权威检出 / 陈旧 clone / build* 残留 / 镜像内 /src）单一出处在
# ci/166_PATHS.tsv，由 ci/paths166.py 读取；探针在报「文件不存在」前先核对检出身份。REPO 只指权威检出。
REPO=/home/albus/strata166/pr/strata-fork
# r15: BUILD must be the directory the CANDIDATE_POINTER points at.  It said r34-2 while the
# pointer said build-pipeline-r35, so deploy.sh hashed the WRONG binary (631b5c97 = r34-2) and
# printed it as "new binary identity" -- a false identity check that happened to agree in size.
# 2026-11-14: 必须等于 deploy/CANDIDATE_POINTER.tsv 的 build_dir —— 否则 deploy.sh 会把
# 陈旧 build-r28 的 5e63174d 当成 "new binary"，与候选指针 631b5c97 不一致（D21/D12 同类）。
# build-r28 只作历史归档。
# W1344/P1553: 上面那条规则一直是「人必须记得手工同步」，而它已经失配过一次（这一行
# 曾钉在 build-pipeline-r35，生产引擎却在 w1322/build_13085 编）。所以 BUILD 现在默认
# 从 CANDIDATE_POINTER.tsv 读：指针是 deploy.sh 与 D34 用的是同一份，读它就不会各自过期。
_CONFIG_DIR=$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)
_POINTER=$(dirname "$_CONFIG_DIR")/deploy/CANDIDATE_POINTER.tsv
BUILD=${BUILD:-$(awk -F'\t' '$1=="build_dir"{print $2; exit}' "$_POINTER" 2>/dev/null)}
BUILD=${BUILD:-/home/albus/strata166/build-pipeline-r35}  # 兜底：指针缺失时才用
SRC_MOUNT=/src                                    # container path of $REPO

# --- runtime / production ------------------------------------------------------
DATA=/home/albus/strata166/data
BIN=$DATA/bin
# W1344/P1553: 这三项曾停在 iq4_xs / 0.2.10-101，而生产早已是 q4kxl-v2 / mi50-u0.2.29-…-101。
# 照旧值走 deploy.sh 会读一份没人用的 config、在重启后拿旧 ELOG 判「权重没变」，并在装机时
# 报一个不存在的镜像 tag。默认值改成生产实况；换代时改这里（deploy.sh 0 步会断言它们存在，
# 不再静默走错）。
# W1458: two models = two config sets, never overwritten by each other:
#   qwen38  $DATA/strata-qwen38flash-udq4kxl-v2.json  (md5 387853d7...)
#   dsv41   $DATA/strata-dsv41-iq1_m.json             (md5 d277f80f...)
# strata-active.json is a symlink to whichever set serves now (repoint + restart to switch).
CFG=$DATA/strata-active.json
ELOG=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("log",""))' "$CFG" 2>/dev/null)
case "$ELOG" in /data/*) ELOG="$DATA/${ELOG#/data/}" ;; esac   # config log paths are container paths
ELOG=${ELOG:-$DATA/strata-dsv41-iq1_m.log}
CONTAINER=strata166-407
# IMG 不写死：构建要用生产容器**现在**跑的那个镜像，写死的 tag 一定会过期。
# 容器不可达时退回显式传入（IMG=…），为空则 build.sh 会在 docker run 处失败而不是编出别的镜像的东西。
IMG=${IMG:-$(docker inspect -f '{{.Config.Image}}' "${CONTAINER:-strata166-407}" 2>/dev/null)}
HEALTH=http://127.0.0.1:8090/health

# --- pipeline state ------------------------------------------------------------
CI=/home/albus/strata166/ci
STATE=$CI/state
HISTORY=$STATE/prod_history.tsv
# W1378/P1636: the task ledger (round rows), distinct from HISTORY (production install rows).
# deploy.sh preflight reads it to assert that every evidence file a closed row cites is
# present in the deploy host's mirror; PROGRESS names it here so no other file hardcodes it.
PROGRESS=${PROGRESS:-$(dirname "$CI")/deploy/PROGRESS.tsv}
BACKUPS=$STATE/backups

# --- gates ---------------------------------------------------------------------
# Health must come back within this many seconds (measured: 233-290 s, seen 300+ once).
HEALTH_TIMEOUT=${HEALTH_TIMEOUT:-420}
# VRAM headroom: the engine must leave at least this much free, or the config grew.
VRAM_MIN_FREE_BYTES=${VRAM_MIN_FREE_BYTES:-300000000}
# The R-table rows a shape may declare.  Anything else is a typo, not a tuning choice.
ALLOWED_WAVE_ROWS="1 2 4"
# Tag prefix a deployable commit must carry.
TAG_PREFIX=mi50-

mkdir -p "$STATE" "$BACKUPS" 2>/dev/null || true

# --- staleness of the candidate pointer (W1344/P1554) ---------------------------
# CANDIDATE_POINTER.tsv is "the candidate to install", not "what is running".  It sat at
# r64/W1159 (strata-0.1.62, 2026-11-20) while production ran 0.1.77 (2026-12-08): 19 days and
# 15 point releases.  Reading BUILD from it is still the right single source -- deploy.sh step 2
# refuses a 20-day engine diff by itself -- but a stale pointer must be visible, or the next
# person reads deploy.sh's refusal as a build problem.  This only warns; it changes nothing.
_ptr_exe=$(awk -F'\t' '$1=="exe"{print $2; exit}' "$_POINTER" 2>/dev/null)
_cur_exe=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("exe",""))' "$CFG" 2>/dev/null)
if [ -n "$_ptr_exe" ] && [ -n "$_cur_exe" ] && [ "$_ptr_exe" != "$_cur_exe" ]; then
  _oldest=$(printf '%s\n%s\n' "$_cur_exe" "$_ptr_exe" | sort -V | head -1)
  [ "$_oldest" = "$_ptr_exe" ] && echo "WARN(config.sh): CANDIDATE_POINTER 的候选 $_ptr_exe 比生产 $_cur_exe 老 —— 它不是本轮的候选（P1554：指针停在 r64/W1159）" >&2
fi
# A build directory that is not there makes deploy.sh stop at step 3 with "no binary at
# /…/strata", which reads like a broken build rather than "there is no candidate".  Say it here.
if [ -n "${BUILD:-}" ] && [ ! -f "$BUILD/strata" ]; then
  echo "WARN(config.sh): BUILD=$BUILD 下没有 strata —— 没有可装的候选；要么显式 BUILD=<这轮构建目录>，要么先走完一次构建（deploy.sh 会停在第 3 步）" >&2
fi

# --- host-local overrides (W1379/P1639) -----------------------------------------
# Not tracked, not mirrored, not compared: this is where REPO=/home/albus/w1376/repo and any
# other per-host path belongs.  Last, so it overrides everything above.
if [ -f "$_CONFIG_DIR/host.local.sh" ]; then
  . "$_CONFIG_DIR/host.local.sh"
fi
