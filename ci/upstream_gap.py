#!/usr/bin/env python3
"""upstream_gap -- how far this fork actually is from upstream, in one number that a report can quote.

Every four-section report has said "落后 0 / 领先 899" and every one of those was measured against the
*v0.2.29 tag* -- the fork's own base.  Measured against upstream's tip (7db50583b, 2026-12-09) the same
tree is **156 commits behind**, and 20 of the files upstream changed are files this fork also changed.
Two true sentences, and only one of them was ever printed; the reader takes "落后 0" to mean "up to date".

This tool prints both, and the overlap, so the number in the report cannot pick the flattering one:

  python3 ci/upstream_gap.py [--upstream upstream/main] [--base v0.2.29] [--self-test]

It never fetches: a stale ref is reported as stale (age of the ref's tip in days), because a fetch that
silently fails is how the last stale ref went unnoticed for four days.
"""
import argparse
import json
import datetime
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))


def git(*args):
    return subprocess.run(["git"] + list(args), cwd=ROOT, capture_output=True, text=True)


def counts(a, b):
    r = git("rev-list", "--left-right", "--count", "%s...%s" % (a, b))
    if r.returncode != 0:
        return None
    p = r.stdout.split()
    return int(p[0]), int(p[1])          # (left-only, right-only)


def set_root(path):
    global ROOT
    ROOT = os.path.abspath(path)


def gap(upstream, base):
    out = {}
    have = git("rev-parse", "--verify", "--quiet", upstream).returncode == 0
    out["ref_exists"] = have
    if not have:
        return out
    out["ahead_of_upstream"], out["behind_upstream"] = counts("HEAD", upstream)
    out["base_to_upstream"] = counts(base, upstream)[1] if counts(base, upstream) else None
    tip = git("log", "-1", "--format=%h\x1f%ad\x1f%s", "--date=short", upstream).stdout.strip()
    if tip:
        h, d, s = tip.split("\x1f", 2)
        out["upstream_tip"] = (h, d, s)
        try:
            age = (datetime.date.today() - datetime.date.fromisoformat(d)).days
        except ValueError:
            age = None
        out["ref_age_days"] = age
    a = git("diff", "--name-only", "%s..%s" % (base, upstream)).stdout.splitlines()
    b = git("diff", "--name-only", "%s..HEAD" % base).stdout.splitlines()
    out["upstream_files"] = len(a)
    out["our_files"] = len(b)
    out["shared"] = sorted(set(a) & set(b))
    return out


def self_test():
    """The arithmetic is the point, so it is tested on a synthetic repo with a known answer."""
    import tempfile
    ok = []

    def case(n, c, d=""):
        ok.append((n, bool(c), d))

    with tempfile.TemporaryDirectory() as tmp:
        def run(*a):
            return subprocess.run(["git"] + list(a), cwd=tmp, capture_output=True, text=True)

        run("init", "-q", "-b", "main")
        run("config", "user.email", "a@b.c")
        run("config", "user.name", "t")
        open(os.path.join(tmp, "shared.txt"), "w").write("1\n")
        open(os.path.join(tmp, "ours.txt"), "w").write("1\n")
        run("add", "-A")
        run("commit", "-qm", "base")
        run("tag", "v0.2.29")
        run("checkout", "-qb", "fork")
        open(os.path.join(tmp, "shared.txt"), "w").write("1.5\n")   # the same file upstream will touch
        run("commit", "-qam", "our change")
        open(os.path.join(tmp, "ours.txt"), "w").write("2\n")
        run("commit", "-qam", "our second change")
        run("checkout", "-q", "main")
        open(os.path.join(tmp, "shared.txt"), "w").write("2\n")
        open(os.path.join(tmp, "theirs.txt"), "w").write("1\n")
        run("add", "-A")
        run("commit", "-qm", "upstream change")
        run("checkout", "-q", "fork")

        g = gap_here(tmp, "main", "v0.2.29")
        case("ahead/behind are counted against the upstream tip", g.get("behind_upstream") == 1
             and g.get("ahead_of_upstream") == 2, str(g.get("behind_upstream")) + "/" + str(g.get("ahead_of_upstream")))
        case("the base tag distance is separate from the tip distance",
             g.get("base_to_upstream") == 1, str(g.get("base_to_upstream")))
        case("the overlap names the file both sides changed",
             g.get("shared") == ["shared.txt"], str(g.get("shared")))
        case("a missing ref is reported, not counted as zero", not gap_here(tmp, "nope", "v0.2.29")["ref_exists"])

    # W1359: the API path is arithmetic on a payload, so it is tested on payloads -- including the two
    # shapes that must not read as "behind 0".
    diverged = {
        # the payload's own direction: ahead_by = only upstream has it (181), behind_by = only we have it
        "status": "diverged", "ahead_by": 181, "behind_by": 902,
        "commits": [{"sha": "a" * 40}],
        "head_commit": {"sha": "68d642db5" + "0" * 31,
                        "commit": {"committer": {"date": "2026-12-12T01:47:57Z"},
                                   "message": "tests: the Terminal's Pictures screen\n\nbody"}},
        "files": [{"filename": "engine/x.cpp"}],
    }
    rel = {"tag_name": "v0.2.30", "published_at": "2026-12-12T19:29:07Z"}
    c1 = parse_compare(diverged, rel)
    # the payload is <our branch>...<upstream>, so ahead_by counts what upstream has that we do not
    case("the compare payload gives behind/ahead in OUR direction",
         c1["behind"] == 181 and c1["ahead"] == 902, str(c1.get("behind")) + "/" + str(c1.get("ahead")))
    case("the tip and the release come from the payload", c1["tip_sha"] == "68d642db5"
         and c1["release"] == "v0.2.30" and c1["tip_date"].startswith("2026-12-12"))
    case("an API error is not behind 0", parse_compare({"__error__": "HTTP 404 Not Found"})["ok"] is False)
    case("a payload without behind_by is refused, not read as zero",
         parse_compare({"status": "identical"})["ok"] is False)
    case("a real 'identical' payload does read as zero",
         parse_compare({"behind_by": 0, "ahead_by": 0, "commits": [], "files": []})["behind"] == 0)
    case("the tip is upstream's, taken from the last commit when head_commit is thin",
         parse_compare({"ahead_by": 3, "behind_by": 0,
                        "commits": [{"sha": "b" * 40, "commit": {"message": "one",
                                                                "committer": {"date": "2026-12-01T00:00:00Z"}}},
                                    {"sha": "68d642db5" + "0" * 31, "commit": {"message": "tip subject",
                                                                              "committer": {"date": "2026-12-12T01:47:57Z"}}}],
                        "head_commit": {"sha": "68d642db5" + "0" * 31, "commit": {}}})["tip_sha"] == "68d642db5")

    bad = [n for n, c, _ in ok if not c]
    for n, c, d in ok:
        print("  %s %s%s" % ("PASS" if c else "FAIL", n, "" if c else "  <- " + d[:200]))
    print("self-test: %d/%d" % (len(ok) - len(bad), len(ok)))
    return 0 if not bad else 1


# ---------------------------------------------------------------- github path (W1359)
# The local ref is the thing that lied: `upstream/main` was never fetched, so "behind 0" described our own
# tag.  On 2026-12-12 the real answer was behind=181 and upstream had released v0.2.30 an hour earlier, which
# no local ref could have known.  This path asks the server, needs only a token, and is therefore the only
# number the report should quote when a ref is stale.

def _api(path, token, timeout=40):
    import urllib.request
    import urllib.error
    req = urllib.request.Request("https://api.github.com" + path, headers={
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "User-Agent": "strata-upstream-gap",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"__error__": "HTTP %d %s" % (e.code, e.reason)}
    except Exception as e:                                   # noqa: BLE001 - network, any shape
        return {"__error__": str(e)[:160]}


def parse_compare(d, latest=None):
    """Turn a compare payload into the same numbers the git path produces.  Tested by fixtures."""
    if not isinstance(d, dict) or d.get("__error__"):
        return {"ok": False, "error": (d or {}).get("__error__", "not an object")}
    if "behind_by" not in d:
        return {"ok": False, "error": "no behind_by in payload (wrong endpoint?)"}
    tip = d.get("commits") or []
    head = d.get("head_commit") or {}
    # /compare/<base>...<head> is asked as <our fork branch>...<upstream branch>, so:
    #   ahead_by  = commits reachable from upstream and not from us  -> WE ARE BEHIND BY THIS
    #   behind_by = commits reachable from us and not from upstream  -> we are AHEAD BY THIS
    # W1359: the first version printed them the other way round (behind=902, tip of our own branch),
    # which is the same class of mistake as quoting our own tag as upstream's distance.
    behind = int(d.get("ahead_by") or 0)
    ahead = int(d.get("behind_by") or 0)
    files = d.get("files") or []
    last = tip[-1] if tip else {}
    if not ((head.get("commit") or {}).get("committer") or {}).get("date"):
        head = last or head
    return {
        "ok": True,
        "behind": behind,
        "ahead": ahead,
        "status": d.get("status"),
        "tip_sha": (head.get("sha") or (tip[-1]["sha"] if tip else ""))[:9],
        "tip_date": ((head.get("commit") or {}).get("committer") or {}).get("date", "")[:19],
        "tip_subject": (((head.get("commit") or {}).get("message") or "").splitlines() or [""])[0][:70],
        "fetchable_files": len(files),          # the API caps this list; 300 means "at least 300"
        "release": (latest or {}).get("tag_name"),
        "release_at": ((latest or {}).get("published_at") or "")[:19],
    }


def gap_github(upstream_repo, fork_repo, branch, base_branch, token, latest=True):
    cmp_path = "/repos/%s/compare/%s:%s...%s" % (upstream_repo, fork_repo.split("/")[0], branch, base_branch)
    c = _api(cmp_path, token)
    rel = _api("/repos/%s/releases/latest" % upstream_repo, token) if latest else None
    return parse_compare(c, rel if isinstance(rel, dict) else None)


def gap_here(root, upstream, base):
    global ROOT
    saved, ROOT = ROOT, root
    try:
        return gap(upstream, base)
    finally:
        ROOT = saved


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", help="the checkout to read (default: the repo this file is in)")
    ap.add_argument("--upstream", default="upstream/main")
    ap.add_argument("--base", default="v0.2.29")
    ap.add_argument("--github", action="store_true",
                    help="ask the API instead of the local ref (the local ref may be our own base tag)")
    ap.add_argument("--upstream-repo", default="Niko1221/Strata")
    ap.add_argument("--fork-repo", default="phoenixclyde/Strata")
    ap.add_argument("--branch", default="gfx906/mi50")
    ap.add_argument("--base-branch", default="main")
    ap.add_argument("--token-file", default="/home/albus/.config/strata/gh_token")
    ap.add_argument("--from-json", help="parse a saved compare payload instead of the network (fixtures)")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if a.from_json or a.github:
        if a.from_json:
            payload = json.load(open(a.from_json, encoding="utf-8"))
            rel = {}
            if os.path.exists(a.token_file) and a.github:
                rel = _api("/repos/%s/releases/latest" % a.upstream_repo,
                           open(a.token_file, encoding="utf-8").read().strip()) or {}
            g2 = parse_compare(payload, rel)
        else:
            token = os.environ.get("STRATA_GH_TOKEN") or ""
            if not token and os.path.exists(a.token_file):
                token = open(a.token_file, encoding="utf-8").read().strip()
            if not token:
                print("UPSTREAM_GAP: FAIL --github needs a token (STRATA_GH_TOKEN or %s); "
                      "refusing to print a number I cannot check" % a.token_file)
                return 2
            g2 = gap_github(a.upstream_repo, a.fork_repo, a.branch, a.base_branch, token)
        if not g2.get("ok"):
            print("UPSTREAM_GAP: FAIL cannot read the comparison: %s" % g2.get("error"))
            return 2
        print("upstream tip %s (%s): %s" % (g2["tip_sha"], g2["tip_date"], g2["tip_subject"]))
        print("HEAD vs upstream (github api): ahead %d / behind %d" % (g2["ahead"], g2["behind"]))
        if g2.get("release"):
            print("latest upstream release %s (%s)" % (g2["release"], g2["release_at"]))
        if g2["fetchable_files"] >= 300:
            print("  NOTE the compare payload lists at most 300 files; %d means 'at least 300'"
                  % g2["fetchable_files"])
        print("UPSTREAM_GAP: behind=%d (github api, tip %s) release=%s"
              % (g2["behind"], g2["tip_sha"], g2.get("release") or "-"))
        return 0
    if a.root:
        set_root(a.root)
    g = gap(a.upstream, a.base)
    if not g["ref_exists"]:
        print("SKIP: no %s ref here -- run this where upstream is fetched" % a.upstream)
        return 0
    h, d, s = g["upstream_tip"]
    print("upstream tip %s (%s, %s d ago): %s" % (h, d, g["ref_age_days"], s[:70]))
    print("HEAD vs upstream: ahead %d / behind %d" % (g["ahead_of_upstream"], g["behind_upstream"]))
    print("base %s -> upstream: %s commits" % (a.base, g["base_to_upstream"]))
    print("files: upstream %d, ours %d, both %d" % (g["upstream_files"], g["our_files"], len(g["shared"])))
    for f in g["shared"][:15]:
        print("  both: " + f)
    if g.get("base_to_upstream") == 0:
        print("  WARN the upstream ref IS our base tag (%s) -- it has never been fetched; any 'behind 0' "
              "read from this ref is a statement about the ref, not about upstream" % a.base)
    if g["ref_age_days"] and g["ref_age_days"] > 2:
        print("  WARN the upstream ref is %d days old -- fetch it before quoting this number"
              % g["ref_age_days"])
    print("UPSTREAM_GAP: behind=%d shared=%d ref_age=%sd"
          % (g["behind_upstream"], len(g["shared"]), g["ref_age_days"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
