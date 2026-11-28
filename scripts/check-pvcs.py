#!/usr/bin/env python3
"""Fail when a chart change would rename or replace a PersistentVolumeClaim.

Argo CD prunes any PVC that is no longer rendered, and the storage classes here delete the
volume with it. With the bjw-s app-template chart, removing one of two volumes (for example
the old Postgres volume) renames the other one, so the app gets an empty volume and the old
one is deleted with its data. This renders every changed chart on the base branch and on this
branch and compares the PVC names.

- A PVC removed and another added in the same app: FAIL (it may be a rename).
- A PVC only removed: NOTICE (it is intended, so check the PR says so).
- Accepted changes go in scripts/check-pvcs.allow, one `app/pvc-name` per line.

Needs helm and PyYAML. Usage: check-pvcs.py [--base REF] [--head REF]
Without --head it checks your working tree.
"""
import argparse
import pathlib
import shutil
import subprocess
import sys
import tempfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
ALLOW = ROOT / "scripts" / "check-pvcs.allow"


def run(*args, cwd=ROOT, check=True):
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if check and p.returncode:
        sys.exit(f"error: {' '.join(args[:3])} failed: {p.stderr.strip()[:400]}")
    return p


def chart_of(path):
    parts = pathlib.PurePosixPath(path).parts
    if len(parts) >= 4 and parts[1] == "bootstrap" and parts[2] == "charts":
        return "/".join(parts[:4])
    if len(parts) >= 3 and parts[0] == "k8s":
        return "/".join(parts[:3])
    return None


def changed_charts(base, head):
    args = ["git", "diff", "--name-only", base] + ([head] if head else []) + ["--", "k8s"]
    names = run(*args).stdout.split()
    return sorted({c for c in map(chart_of, names) if c})


def pvc_names(chart, ref):
    """PVC names a chart renders at a git ref (None = working tree). None if the chart is absent."""
    tmp = pathlib.Path(tempfile.mkdtemp())
    try:
        if ref is None:
            src = ROOT / chart
            if not (src / "Chart.yaml").exists():
                return None
            shutil.copytree(src, tmp / chart, ignore=shutil.ignore_patterns("charts", "Chart.lock"))
        else:
            if run("git", "cat-file", "-e", f"{ref}:{chart}/Chart.yaml", check=False).returncode:
                return None
            (tmp / chart).mkdir(parents=True)
            tar = subprocess.run(["git", "archive", ref, "--", chart], cwd=ROOT, capture_output=True)
            subprocess.run(["tar", "-x", "-C", str(tmp)], input=tar.stdout, check=True)
        d = tmp / chart
        run("helm", "dependency", "build", str(d))
        app = d.name
        out = run("helm", "template", app, str(d), "--namespace", app).stdout
        return {doc["metadata"]["name"] for doc in yaml.safe_load_all(out)
                if doc and doc.get("kind") == "PersistentVolumeClaim"}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def allowed():
    if not ALLOW.exists():
        return set()
    return {l.split("#")[0].strip() for l in ALLOW.read_text().splitlines() if l.split("#")[0].strip()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="origin/main")
    ap.add_argument("--head", default=None)
    args = ap.parse_args()
    ok = allowed()
    failures = 0
    charts = changed_charts(args.base, args.head)
    if not charts:
        print("ok: no chart under k8s/ changed")
        return
    for chart in charts:
        app = chart.split("/")[-1]
        before, after = pvc_names(chart, args.base), pvc_names(chart, args.head)
        if before is None or after is None:
            print(f"skip {chart}: {'new' if before is None else 'removed'} chart")
            continue
        removed, added = sorted(before - after), sorted(after - before)
        if not removed:
            print(f"ok   {chart}")
            continue
        unaccepted = [r for r in removed if f"{app}/{r}" not in ok]
        if added and unaccepted:
            failures += 1
            print(f"FAIL {chart}: volume(s) {', '.join(unaccepted)} disappear while {', '.join(added)} appear.")
            print("     This looks like a rename: Argo CD would create empty new volume(s) and prune the old")
            print("     one(s) with their data. Keep the name (app-template: `suffix: <old identifier>` or")
            print("     `existingClaim: <old name>` on the volume), or, if it is really intended, add")
            print(f"     '{app}/<pvc-name>' to scripts/check-pvcs.allow with a comment saying why.")
        else:
            print(f"note {chart}: volume(s) removed: {', '.join(removed)}. Their data is deleted when this merges.")
    if failures:
        sys.exit(1)
    print("ok: no volume is renamed or replaced")


if __name__ == "__main__":
    main()
