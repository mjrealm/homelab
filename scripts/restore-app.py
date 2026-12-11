#!/usr/bin/env python3
"""Restore one app's namespace (objects and volumes) from a Velero backup.

Usage: restore-app.py <app> [--backup <name>] [--list] [--dry-run] [--yes]

Velero skips objects that already exist, so the app's volumes and workloads must be gone
first: remove k8s/<stack>/<app> in a pull request and wait for Argo CD to prune it. Argo CD
leaves the empty namespace behind, which is fine. This script refuses while the namespace
still holds PVCs, Deployments or StatefulSets. It picks the newest Completed backup that includes the
namespace (or the one given with --backup), creates a Velero Restore for that namespace,
waits for it and prints the volumes. Each volume is made from its Longhorn backup on the NAS.

The Restore resource is not managed by Argo CD, so Git does not change. Put the app back
with a second pull request after the restore. Needs kubectl pointed at the real cluster
(context k3s-ansible).
"""
import argparse
import datetime as dt
import json
import re
import subprocess
import sys
import time

CONTEXT = "k3s-ansible"
WAIT_MINUTES = 60
DONE = {"Completed", "PartiallyFailed", "Failed", "FailedValidation"}


def kubectl(*args, stdin=None):
    p = subprocess.run(["kubectl", *args], capture_output=True, text=True, input=stdin)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def fail(msg):
    sys.exit(f"error: {msg}")


def parse(ts):
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")) if ts else None


def pick_backup(app, wanted, list_only=False):
    rc, out, err = kubectl("get", "backups.velero.io", "-n", "velero", "-o", "json")
    if rc:
        fail(f"cannot list Velero backups: {err}")
    found = []
    for b in json.loads(out)["items"]:
        inc = b["spec"].get("includedNamespaces") or ["*"]
        exc = b["spec"].get("excludedNamespaces") or []
        if app in exc or not ("*" in inc or app in inc):
            continue
        status = b.get("status") or {}
        if status.get("phase") != "Completed" or not status.get("startTimestamp"):
            continue
        found.append((parse(status["startTimestamp"]), b["metadata"]["name"]))
    found.sort(reverse=True)
    if list_only:
        if not found:
            fail(f"no Completed Velero backup includes the namespace '{app}'")
        print(f"Completed backups that include '{app}', newest first (use BACKUP=<name>):")
        for t, n in found:
            print(f"  {n}   {t.astimezone():%Y-%m-%d %H:%M %Z}")
        sys.exit(0)
    if wanted:
        for t, n in found:
            if n == wanted:
                return t, n
        names = ", ".join(n for _, n in found[:5]) or "none"
        fail(f"'{wanted}' is not a Completed backup that includes '{app}'. Newest that do: {names}")
    if not found:
        fail(f"no Completed Velero backup includes the namespace '{app}'. Run: velero backup get")
    return found[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("app")
    ap.add_argument("--backup", default="")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--yes", action="store_true")
    a = ap.parse_args()
    app = a.app
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", app):
        fail("usage: make restore-app APP=<app>   (the app's name: its namespace and its folder under k8s/)")

    rc, ctx, err = kubectl("config", "current-context")
    if rc or ctx != CONTEXT:
        fail(f"kubectl context is '{ctx or err}', expected '{CONTEXT}'. Run: make kubeconfig")

    if a.list:
        pick_backup(app, "", list_only=True)

    rc, out, err = kubectl("get", "pvc,deployments,statefulsets", "-n", app, "-o", "name")
    if rc:
        fail(f"cannot read namespace '{app}': {err}")
    if out:
        fail(
            f"namespace '{app}' still has objects:\n  " + out.replace("\n", "\n  ") + "\n"
            f"Velero skips objects that already exist, so a restore would keep the current, possibly empty, volumes.\n"
            f"  1. Remove k8s/<stack>/{app} in a pull request and merge it.\n"
            f"  2. Wait until 'kubectl get pvc,deployments -n {app}' says 'No resources found'.\n"
            f"     (Argo CD leaves the empty namespace behind. That is fine.)\n"
            f"  3. Run this command again.")

    started, backup = pick_backup(app, a.backup)
    age = dt.datetime.now(dt.timezone.utc) - started
    print(f"App:     {app}")
    print(f"Backup:  {backup}")
    print(f"Taken:   {started.astimezone():%Y-%m-%d %H:%M %Z} ({age.days}d {age.seconds // 3600}h ago)")
    print("Data written after that time is not in the backup.")
    if a.dry_run:
        print("Dry run: nothing changed.")
        return
    if not a.yes:
        if not sys.stdin.isatty():
            fail("not a terminal: pass --yes (make: ARGS=--yes) to restore without asking")
        if input(f"Type '{app}' to restore it from this backup: ").strip() != app:
            fail("not confirmed, nothing changed")

    name = f"{app}-restore-{dt.datetime.now(dt.timezone.utc):%Y%m%d-%H%M%S}"
    manifest = {
        "apiVersion": "velero.io/v1",
        "kind": "Restore",
        "metadata": {"name": name, "namespace": "velero"},
        "spec": {"backupName": backup, "includedNamespaces": [app]},
    }
    rc, _, err = kubectl("create", "-f", "-", stdin=json.dumps(manifest))
    if rc:
        fail(f"cannot create the restore: {err}")
    print(f"Created restore {name}")

    deadline = time.time() + WAIT_MINUTES * 60
    last = ""
    while time.time() < deadline:
        rc, out, _ = kubectl("get", "restores.velero.io", name, "-n", "velero", "-o", "json")
        st = (json.loads(out).get("status") or {}) if rc == 0 else {}
        phase = st.get("phase", "")
        if phase != last:
            print(f"  {phase or 'waiting'}")
            last = phase
        if phase in DONE:
            break
        time.sleep(10)
    else:
        fail(f"restore still '{last}' after {WAIT_MINUTES} minutes. Check: velero restore describe {name} --details")

    print(f"Warnings: {st.get('warnings', 0)}  Errors: {st.get('errors', 0)}")
    if phase != "Completed":
        reason = st.get("failureReason") or "see: velero restore describe " + name + " --details"
        fail(f"restore ended as {phase}: {reason}")
    print(f"\nVolumes in '{app}':")
    print(kubectl("get", "pvc", "-n", app)[1] or "  none")
    print(f"\nDone. Longhorn is filling each volume from the NAS; pods start when they are Bound.\n"
          f"Now put the app back: open a pull request that restores k8s/<stack>/{app} (revert the removal).")


if __name__ == "__main__":
    main()
