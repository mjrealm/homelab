#!/usr/bin/env python3
"""Take a database base backup to R2 now, and wait for it. Usage: db-backup.py <app>

For an app whose database runs on CloudNativePG with a Barman backup (an ObjectStore
named <app>-r2 in the app's namespace). Creates a one-off Backup resource for the cluster
<app>-database, waits until it completes or fails, and prints the result.

The Backup resource is not managed by Argo CD, so Git does not need to change. Needs
kubectl pointed at the real cluster (context k3s-ansible).
"""
import datetime as dt
import json
import re
import subprocess
import sys
import time

CONTEXT = "k3s-ansible"
WAIT_MINUTES = 15
CLUSTER = "clusters.postgresql.cnpg.io"
OBJECTSTORE = "objectstores.barmancloud.cnpg.io"
BACKUP = "backups.postgresql.cnpg.io"  # full name: plain "backup" also matches Longhorn's


def kubectl(*args, stdin=None):
    p = subprocess.run(["kubectl", *args], capture_output=True, text=True, input=stdin)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def fail(msg):
    sys.exit(f"error: {msg}")


def main():
    if len(sys.argv) != 2 or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", sys.argv[1]):
        fail("usage: make db-backup APP=<app>   (the app's name: its namespace and its folder under k8s/)")
    app = sys.argv[1]

    rc, ctx, err = kubectl("config", "current-context")
    if rc or ctx != CONTEXT:
        fail(f"kubectl context is '{ctx or err}', expected '{CONTEXT}'. Run: make kubeconfig")

    rc, _, _ = kubectl("get", CLUSTER, f"{app}-database", "-n", app)
    if rc:
        fail(f"no CloudNativePG database '{app}-database' in namespace '{app}'. Check the app name.")
    rc, _, _ = kubectl("get", OBJECTSTORE, f"{app}-r2", "-n", app)
    if rc:
        fail(f"'{app}' has no R2 backup (no ObjectStore '{app}-r2'), so there is nothing to back up to.")

    name = f"{app}-manual-{dt.datetime.now(dt.timezone.utc):%Y%m%d-%H%M%S}"
    manifest = {
        "apiVersion": "postgresql.cnpg.io/v1",
        "kind": "Backup",
        "metadata": {"name": name, "namespace": app},
        "spec": {
            "cluster": {"name": f"{app}-database"},
            "method": "plugin",
            "pluginConfiguration": {"name": "barman-cloud.cloudnative-pg.io"},
        },
    }
    rc, out, err = kubectl("create", "-f", "-", stdin=json.dumps(manifest))
    if rc:
        fail(f"could not create the backup: {err}")
    print(f"Created {name} in namespace {app}. Waiting up to {WAIT_MINUTES} minutes...")

    deadline = time.time() + WAIT_MINUTES * 60
    last = None
    while time.time() < deadline:
        rc, out, err = kubectl("get", BACKUP, name, "-n", app, "-o", "json")
        if rc:
            fail(f"could not read the backup: {err}")
        status = json.loads(out).get("status") or {}
        phase = status.get("phase") or "pending"
        if phase != last:
            print(f"  {phase}")
            last = phase
        if phase == "completed":
            print(f"Done. Backup {name} finished at {status.get('stoppedAt', '?')}.")
            print("Check the restore window with: make backup-status")
            return
        if phase == "failed":
            fail(f"backup {name} failed: {status.get('error') or 'no reason given'}\n"
                 f"  Details: kubectl describe {BACKUP} {name} -n {app}")
        time.sleep(5)
    sys.exit(f"error: backup {name} was still '{last}' after {WAIT_MINUTES} minutes.\n"
             f"  It may still finish. Check: kubectl get {BACKUP} {name} -n {app}")


if __name__ == "__main__":
    main()
