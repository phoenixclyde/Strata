#!/bin/bash
# P1550: write <binary>.prov right after a build produced the bytes.
#
# Two facts only the build site has: which commit the checkout was on, and (for a dirty tree)
# a hash of the diff.  They cannot be reconstructed later -- W1342 measured a production engine
# whose short sha is not a valid object in either the Windows checkout or the 166 one, so the
# bytes were unauditable.  This writes them down while they are still true.
#
# `based_on` is read from deploy/CANDIDATE_POINTER.tsv's built_from -- the SAME value deploy.sh
# hands to D9 as --based-on.  Reading it from one place is the point: a second copy of "which
# commit is this" is how the two sides disagree silently.
#
# This never aborts a build.  A build that cannot record provenance still produced a binary;
# the worst outcome is a binary D9 refuses at install time, and that refusal names the reason.
# So a failure here prints a WARN and returns non-zero, letting the caller record it in
# build.status without throwing away a completed compile.
prov_write() {
  local bin=$1
  shift
  local label="${*:-unspecified}"
  local pointer tool based_on rocmv compiler
  pointer=$(dirname "$CI")/deploy/CANDIDATE_POINTER.tsv
  based_on=$(awk -F'\t' '$1=="built_from"{print $2; exit}' "$pointer" 2>/dev/null)
  tool=$HERE/engine_prov.py
  [ -f "$tool" ] || tool=$REPO/tools/packaging/engine_prov.py
  if [ ! -f "$bin" ]; then
    echo "WARN: prov_write: no binary at $bin" >&2
    return 1
  fi
  if [ ! -f "$tool" ]; then
    echo "WARN: prov_write: engine_prov.py not found (looked in $HERE and $REPO/tools/packaging)" >&2
    return 1
  fi
  if [ -z "${based_on:-}" ]; then
    echo "WARN: prov_write: no built_from in $pointer -- D9 will refuse $bin" >&2
    return 1
  fi
  rocmv=$(cat /opt/rocm/.info/version 2>/dev/null || echo unknown)
  compiler=$(strings -a "$bin" 2>/dev/null | grep -m1 -oE 'clang version [0-9.]+' || echo unknown)
  python3 "$tool" --write --binary "$bin" --based-on "$based_on" --src "$REPO" \
    --builder "$label" --rocm "$rocmv" --compiler "$compiler"
}
