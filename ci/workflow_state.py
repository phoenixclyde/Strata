#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""workflow_state -- GitHub Actions workflow states as a register plus a checker.

W1412 (P1576).  ci/ci_wiring.py answers "would this workflow fire on the branch we push?".
It cannot answer "is it switched on at all".  GitHub keeps a per-workflow state
(active / disabled_manually / disabled_inactivity) in repository settings, not in the
tree: a required gate can be switched off in one click while the file still says
everything is wired.  W1352 found 5 workflows `disabled_manually` with `runs.total_count`
== 0 -- not broken and disabled, but never allowed to run once.  Two read-only ones
(title-area, scripts-test) were enabled there; the other 3 (intake, reopen, docker-images)
were left for the owner.

W1412 decision (owner delegated): keep those 3 disabled, every required gate active, the
two read-only helpers stay active.  That decision is the table `ci/WORKFLOW_STATE.tsv`,
and this tool checks both halves:

  tree  -- every file in .github/workflows/ is registered exactly once, its kind agrees
           with ci/CI_WIRING.tsv, a required workflow must be expected active, and a
           workflow expected disabled needs kind=opt_in plus a written reason.
  live  -- `--live` asks the GitHub API for each workflow's state and compares it with
           the table (`--states-json FILE` replays a recorded payload offline).
  --self-test -- fixtures only; no network, no git, no repository files.

A switched-off gate looks exactly like a gate with nothing to do; that is why the answer
has to be a table and a check, not a memory.

Usage
  python3 ci/workflow_state.py --repo .                 tree register check
  python3 ci/workflow_state.py --live                   tree + live GitHub state compare
  python3 ci/workflow_state.py --states-json api.json   tree + recorded payload compare
  python3 ci/workflow_state.py --self-test              fixtures only
Exit 0 pass / tree OK, 1 mismatch, 2 register or transport problem.
"""
import argparse
import io
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SLUG = "phoenixclyde/Strata"
DEFAULT_TOKEN_FILE = os.path.join("~", ".config", "strata", "gh_token")
HEADER = ["workflow", "kind", "expected", "reason", "decided"]
KINDS = ("required", "opt_in")
STATES = ("active", "disabled_manually")


def _read_lines(path):
    with io.open(path, encoding="utf-8-sig") as f:
        return f.read().splitlines()


def read_tsv(path, header):
    """Rows as dicts with their 1-based line number.  Returns (rows, error)."""
    try:
        lines = _read_lines(path)
    except OSError as e:
        return None, "cannot read %s: %s" % (path, e)
    rows, seen_header = [], False
    for n, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        c = line.split("\t")
        if not seen_header:
            if c[:len(header)] != header:
                return None, "%s line %d: header is %r, want %r" % (path, n, c, header)
            seen_header = True
            continue
        d = dict(zip(header, c))
        d["_line"] = n
        d["_cols"] = len(c)
        rows.append(d)
    if not seen_header:
        return None, "%s has no header row" % path
    return rows, None


def read_register(path):
    rows, err = read_tsv(path, HEADER)
    if err:
        return None, err
    for r in rows:
        if r["_cols"] != len(HEADER):
            return None, "%s line %d: %d columns, want %d" % (path, r["_line"], r["_cols"], len(HEADER))
    return rows, None


def read_wiring(path):
    rows, err = read_tsv(path, ["workflow", "must_fire_on", "kind", "why"])
    if err:
        return None, err
    for r in rows:
        if r["kind"] not in KINDS:
            return None, "%s line %d: kind=%r" % (path, r["_line"], r["kind"])
    return rows, None


def validate_tree(repo, rows, wiring_rows):
    """The register and the tree/wiring must say the same thing.  Pure function of rows + repo."""
    fails = []
    wf_dir = os.path.join(repo, ".github", "workflows")
    try:
        present = sorted(f for f in os.listdir(wf_dir) if f.endswith((".yml", ".yaml")))
    except OSError as e:
        return ["cannot list %s: %s" % (wf_dir, e)]
    by_name, dup = {}, []
    for r in rows:
        w = r["workflow"]
        if w in by_name:
            dup.append(w)
        by_name[w] = r
    for w in sorted(set(dup)):
        fails.append("duplicate register row for %s" % w)
    wiring_kind = {}
    for w in wiring_rows:
        wiring_kind[w["workflow"]] = w["kind"]
    for r in rows:
        w = r["workflow"]
        ln = r.get("_line", 0)
        if r["kind"] not in KINDS:
            fails.append("line %d %s: kind=%r not in %s" % (ln, w, r["kind"], "/".join(KINDS)))
        if r["expected"] not in STATES:
            fails.append("line %d %s: expected=%r not in %s" % (ln, w, r["expected"], "/".join(STATES)))
        if not (r.get("reason") or "").strip():
            fails.append("line %d %s: empty reason" % (ln, w))
        if not (r.get("decided") or "").strip():
            fails.append("line %d %s: empty decided (which round decided this state)" % (ln, w))
        if r["kind"] == "required" and r["expected"] != "active":
            fails.append("%s: kind=required but expected=%s -- a required gate must be active"
                         % (w, r["expected"]))
        if r["kind"] != "opt_in" and r["expected"] == "disabled_manually":
            fails.append("%s: expected disabled_manually but kind=%s" % (w, r["kind"]))
        if w not in wiring_kind:
            fails.append("%s: in ci/WORKFLOW_STATE.tsv but not in ci/CI_WIRING.tsv" % w)
        elif wiring_kind[w] != r["kind"]:
            fails.append("%s: kind=%s here but ci/CI_WIRING.tsv says %s"
                         % (w, r["kind"], wiring_kind[w]))
    for w in sorted(by_name):
        if w not in present:
            fails.append("register names %s but %s has no such file" % (w, wf_dir))
    for f in present:
        if f not in by_name:
            fails.append("%s is not in ci/WORKFLOW_STATE.tsv -- register its expected state" % f)
    for w in sorted(wiring_kind):
        if w not in by_name:
            fails.append("%s is in ci/CI_WIRING.tsv but not in ci/WORKFLOW_STATE.tsv" % w)
    return fails


def compare_states(rows, payload):
    """Compare register `expected` with a GitHub `actions/workflows` payload (dict or list)."""
    if isinstance(payload, dict) and isinstance(payload.get("workflows"), list):
        items = payload["workflows"]
    elif isinstance(payload, list):
        items = payload
    else:
        return ["payload is neither a list nor {'workflows': [...]}"]
    actual, fails = {}, []
    for it in items:
        if not isinstance(it, dict):
            fails.append("payload item is not an object")
            continue
        path = it.get("path") or ""
        state = it.get("state") or ""
        # repo-managed entries (dynamic/dependabot/update-graph, ...) are not files in the tree
        if not path.startswith(".github/workflows/"):
            continue
        name = path.rsplit("/", 1)[-1]
        if name in actual:
            fails.append("%s: returned twice by GitHub" % name)
        actual[name] = state
    registered = {r["workflow"] for r in rows}
    for r in rows:
        w = r["workflow"]
        if w not in actual:
            fails.append("%s: registered but GitHub did not return it" % w)
        elif actual[w] != r["expected"]:
            fails.append("%s: expected %s, GitHub says %s" % (w, r["expected"], actual[w]))
    for w in sorted(actual):
        if w not in registered:
            fails.append("%s: returned by GitHub but not in ci/WORKFLOW_STATE.tsv" % w)
    return fails


def resolve_token(token_file):
    if token_file:
        if not os.path.isfile(token_file):
            return None, "token file %s does not exist" % token_file
        with io.open(token_file, encoding="utf-8-sig") as f:
            t = f.read().strip()
        return (t, None) if t else (None, "token file %s is empty" % token_file)
    for env in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(env):
            return os.environ[env], None
    p = os.path.expanduser(DEFAULT_TOKEN_FILE)
    if os.path.isfile(p):
        with io.open(p, encoding="utf-8-sig") as f:
            t = f.read().strip()
        if t:
            return t, None
        return None, "%s is empty" % p
    return None, "no --token-file, GITHUB_TOKEN/GH_TOKEN unset, %s absent" % p


def fetch_workflows(slug, token, timeout=25):
    url = "https://api.github.com/repos/%s/actions/workflows?per_page=100" % slug
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer %s" % token,
        "User-Agent": "strata-workflow-state",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def self_test():
    ok = []

    def case(name, cond, detail=""):
        ok.append((name, bool(cond), detail))

    def wf(path, names, body="name: x\non: push\n"):
        os.makedirs(path, exist_ok=True)
        for n in names:
            io.open(os.path.join(path, n), "w", encoding="utf-8", newline="\n").write(body)

    good_rows = [
        {"workflow": "a.yml", "kind": "required", "expected": "active", "reason": "r", "decided": "W1", "_line": 2},
        {"workflow": "b.yml", "kind": "opt_in", "expected": "disabled_manually", "reason": "r", "decided": "W1", "_line": 3},
    ]
    good_wiring = [
        {"workflow": "a.yml", "must_fire_on": "gfx906/mi50", "kind": "required", "why": "w"},
        {"workflow": "b.yml", "must_fire_on": "-", "kind": "opt_in", "why": "w"},
    ]
    with tempfile.TemporaryDirectory() as tmp:
        d = os.path.join(tmp, ".github", "workflows")
        wf(d, ["a.yml", "b.yml"])
        f = validate_tree(tmp, good_rows, good_wiring)
        case("good tree passes", not f, str(f))

        wf(d, ["c.yml"])
        f = validate_tree(tmp, good_rows, good_wiring)
        case("unregistered workflow file fails", any("c.yml" in x for x in f), str(f))
        os.remove(os.path.join(d, "c.yml"))

        rows = good_rows + [dict(good_rows[1], workflow="c.yml", _line=4)]
        f = validate_tree(tmp, rows, good_wiring + [{"workflow": "c.yml", "must_fire_on": "-", "kind": "opt_in", "why": "w"}])
        case("register naming a missing file fails", any("c.yml" in x and "no such file" in x for x in f), str(f))

        rows = [dict(good_rows[0], expected="disabled_manually"), good_rows[1]]
        f = validate_tree(tmp, rows, good_wiring)
        case("required workflow expected disabled fails", any("required" in x and "a.yml" in x for x in f), str(f))

        # kind mismatch: register says active opt_in, wiring says required
        f = validate_tree(tmp, [good_rows[0], dict(good_rows[1], expected="active")],
                          [good_wiring[0], dict(good_wiring[1], kind="required")])
        case("kind disagreeing with CI_WIRING fails", any("CI_WIRING" in x and "b.yml" in x for x in f), str(f))

        rows = [good_rows[0], dict(good_rows[1], reason=" ")]
        f = validate_tree(tmp, rows, good_wiring)
        case("empty reason fails", any("empty reason" in x for x in f), str(f))

        rows = [good_rows[0], dict(good_rows[0], _line=4), good_rows[1]]
        f = validate_tree(tmp, rows, good_wiring)
        case("duplicate register row fails", any("duplicate" in x for x in f), str(f))

        rows = [good_rows[0], dict(good_rows[1], expected="off")]
        f = validate_tree(tmp, rows, good_wiring)
        case("unknown expected value fails", any("expected=" in x for x in f), str(f))

        rows = [dict(good_rows[0], kind="mandatory"), good_rows[1]]
        f = validate_tree(tmp, rows, good_wiring)
        case("unknown kind fails", any("kind=" in x for x in f), str(f))

        payload = {"total_count": 3, "workflows": [
            {"path": ".github/workflows/a.yml", "state": "active"},
            {"path": ".github/workflows/b.yml", "state": "disabled_manually"},
            {"path": "dynamic/dependabot/dependabot-updates", "state": "active"},
        ]}
        f = compare_states(good_rows, payload)
        case("states matching the register pass", not f, str(f))

        p2 = {"workflows": [
            {"path": ".github/workflows/a.yml", "state": "disabled_manually"},
            {"path": ".github/workflows/b.yml", "state": "disabled_manually"},
        ]}
        f = compare_states(good_rows, p2)
        case("required gate switched off fails", any("a.yml" in x and "disabled_manually" in x for x in f), str(f))

        p3 = {"workflows": [
            {"path": ".github/workflows/a.yml", "state": "active"},
            {"path": ".github/workflows/b.yml", "state": "active"},
        ]}
        f = compare_states(good_rows, p3)
        case("opt-in state differing from register fails", any("b.yml" in x and "expected disabled_manually" in x for x in f), str(f))

        p4 = {"workflows": [
            {"path": ".github/workflows/a.yml", "state": "active"},
            {"path": ".github/workflows/b.yml", "state": "disabled_manually"},
            {"path": ".github/workflows/z.yml", "state": "active"},
        ]}
        f = compare_states(good_rows, p4)
        case("unregistered workflow returned by GitHub fails", any("z.yml" in x for x in f), str(f))

        f = compare_states(good_rows, {"workflows": [{"path": ".github/workflows/a.yml", "state": "active"}]})
        case("registered workflow missing from GitHub fails", any("b.yml" in x and "did not return" in x for x in f), str(f))

        f = compare_states(good_rows, {"message": "Bad credentials"})
        case("malformed payload fails", any("payload" in x for x in f), str(f))

    bad = [x for x in ok if not x[1]]
    for name, cond, detail in ok:
        if not cond:
            print("  MISS  %s -- %s" % (name, detail[:160]))
    print("WORKFLOW_STATE SELF-TEST: %s" % ("PASS (%d/%d)" % (len(ok), len(ok)) if not bad
                                            else "FAIL (%d/%d)" % (len(ok) - len(bad), len(ok))))
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser(description="GitHub Actions workflow state register checker (W1412/P1576)")
    ap.add_argument("--repo", default=os.path.dirname(HERE), help="checkout holding .github/workflows and ci/")
    ap.add_argument("--register", default="", help="default <repo>/ci/WORKFLOW_STATE.tsv")
    ap.add_argument("--wiring", default="", help="default <repo>/ci/CI_WIRING.tsv")
    ap.add_argument("--live", action="store_true", help="compare against GitHub actions/workflows")
    ap.add_argument("--states-json", default="", help="compare against a recorded API payload (file)")
    ap.add_argument("--dump-json", default="", help="with --live: save the raw API payload here")
    ap.add_argument("--slug", default=DEFAULT_SLUG, help="owner/repo for --live (default %s)" % DEFAULT_SLUG)
    ap.add_argument("--token-file", default="", help="file holding the token (default env or ~/.config/strata/gh_token)")
    ap.add_argument("--timeout", type=int, default=25)
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    repo = os.path.abspath(a.repo)
    reg = a.register or os.path.join(repo, "ci", "WORKFLOW_STATE.tsv")
    wr = a.wiring or os.path.join(repo, "ci", "CI_WIRING.tsv")
    rows, err = read_register(reg)
    if err:
        print("WORKFLOW_STATE: FAIL register: %s" % err)
        return 2
    wrows, werr = read_wiring(wr)
    if werr:
        print("WORKFLOW_STATE: FAIL wiring register: %s" % werr)
        return 2
    fails = validate_tree(repo, rows, wrows)
    if fails:
        for x in fails:
            print("  FAIL  %s" % x)
        print("WORKFLOW_STATE: FAIL (%d tree/register issue(s))" % len(fails))
        return 1
    n_act = sum(1 for r in rows if r["expected"] == "active")
    n_dis = sum(1 for r in rows if r["expected"] == "disabled_manually")
    if not a.live and not a.states_json:
        print("WORKFLOW_STATE: TREE OK (%d rows: %d active / %d disabled_manually; live state needs --live or --states-json)"
              % (len(rows), n_act, n_dis))
        return 0
    if a.states_json:
        try:
            with io.open(a.states_json, encoding="utf-8-sig") as f:
                payload = json.load(f)
        except (OSError, ValueError) as e:
            print("WORKFLOW_STATE: FAIL cannot read --states-json %s: %s" % (a.states_json, e))
            return 2
    else:
        token, terr = resolve_token(a.token_file)
        if terr:
            print("WORKFLOW_STATE: NO_TOKEN (%s)" % terr)
            return 2
        try:
            payload = fetch_workflows(a.slug, token, a.timeout)
        except urllib.error.HTTPError as e:
            print("WORKFLOW_STATE: UNREACHABLE (HTTP %s from api.github.com)" % e.code)
            return 2
        except Exception as e:  # timeout, DNS, reset, bad JSON
            print("WORKFLOW_STATE: UNREACHABLE (%s: %s)" % (type(e).__name__, e))
            return 2
        if a.dump_json:
            with io.open(a.dump_json, "w", encoding="utf-8", newline="\n") as f:
                json.dump(payload, f, ensure_ascii=False, indent=1, sort_keys=True)
                f.write("\n")
    sf = compare_states(rows, payload)
    if sf:
        for x in sf:
            print("  FAIL  %s" % x)
        print("WORKFLOW_STATE: FAIL (%d state mismatch(es) against %s)"
              % (len(sf), a.states_json or ("api.github.com %s" % a.slug)))
        return 1
    print("WORKFLOW_STATE: PASS (%d workflows: active %d, disabled_manually %d; required %d all active)"
          % (len(rows), n_act, n_dis, sum(1 for r in rows if r["kind"] == "required")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
