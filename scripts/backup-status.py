#!/usr/bin/env python3
"""Show how far back, and how recent, each backup can restore. Read-only.

Table 1: every database with its own backup (a Barman ObjectStore in R2). Shows the
earliest and newest point you can restore to, from the ObjectStore's recovery window
and the database's own archiver (pg_stat_archiver).

Table 2: every other app namespace, which is only covered by Velero's volume
snapshots. Shows the newest completed Velero backup that includes it.

Needs kubectl pointed at the cluster. Changes nothing.
"""
import datetime as dt
import json
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
STACKS = ("apps", "platform", "ai")


def kubectl(*args):
    p = subprocess.run(["kubectl", *args], capture_output=True, text=True)
    if p.returncode:
        sys.exit(f"kubectl {' '.join(args[:3])} failed: {p.stderr.strip()}")
    return p.stdout


def parse(ts):
    if not ts:
        return None
    ts = ts.replace("Z", "+00:00")
    if " " in ts and "T" not in ts:  # 2026-11-28 18:00:27.7+00
        ts = ts.replace(" ", "T")
        if ts[-3] in "+-" and ":" not in ts[-3:]:
            ts += ":00"
    # Python wants exactly 6 fraction digits; Postgres prints 1 to 6.
    ts = re.sub(r"\.(\d+)", lambda m: "." + m.group(1).ljust(6, "0")[:6], ts)
    return dt.datetime.fromisoformat(ts)


def age(t):
    if not t:
        return "-"
    s = int((dt.datetime.now(dt.timezone.utc) - t).total_seconds())
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 86400:
        return f"{s // 3600} h ago"
    return f"{s // 86400} d ago"


def show(t):
    return f"{t:%Y-%m-%d %H:%M} UTC ({age(t)})" if t else "-"


def table(rows):
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    for n, r in enumerate(rows):
        print("  ".join(str(c).ljust(w) for c, w in zip(r, widths)).rstrip())
        if n == 0:
            print("  ".join("-" * w for w in widths))


def databases():
    out = []
    stores = json.loads(kubectl("get", "objectstores.barmancloud.cnpg.io", "-A", "-o", "json"))["items"]
    clusters = {
        (c["metadata"]["namespace"], c["metadata"]["name"]): c
        for c in json.loads(kubectl("get", "clusters.postgresql.cnpg.io", "-A", "-o", "json"))["items"]
    }
    for s in sorted(stores, key=lambda x: x["metadata"]["namespace"]):
        ns = s["metadata"]["namespace"]
        windows = (s.get("status") or {}).get("serverRecoveryWindow") or {}
        for server, w in windows.items():
            c = clusters.get((ns, server), {})
            primary = (c.get("status") or {}).get("currentPrimary")
            newest = None
            note = ""
            if primary:
                p = subprocess.run(
                    ["kubectl", "exec", "-n", ns, primary, "-c", "postgres", "--", "psql", "-Atc",
                     "select last_archived_time from pg_stat_archiver"],
                    capture_output=True, text=True)
                newest = parse(p.stdout.strip()) if p.returncode == 0 else None
            first = parse(w.get("firstRecoverabilityPoint"))
            last_base = parse(w.get("lastSuccessfulBackupTime"))
            if newest is None:
                note = "no WAL archived yet"
            out.append((ns, server, show(first), show(last_base), show(newest), note))
        if not windows:
            out.append((ns, s["metadata"]["name"], "-", "-", "-", "no base backup yet"))
    return out


def velero():
    namespaces = sorted(
        p.name for stack in STACKS for p in (ROOT / "k8s" / stack).iterdir() if p.is_dir())
    backups = json.loads(kubectl("get", "backups.velero.io", "-n", "velero", "-o", "json"))["items"]
    newest = {}
    for b in backups:
        if (b.get("status") or {}).get("phase") != "Completed":
            continue
        t = parse(b["status"].get("startTimestamp"))
        inc = b["spec"].get("includedNamespaces") or ["*"]
        for ns in namespaces if "*" in inc else inc:
            if ns not in newest or t > newest[ns][0]:
                newest[ns] = (t, b["metadata"]["name"])
    return [(ns, show(newest.get(ns, (None,))[0]), newest.get(ns, (None, "-"))[1]) for ns in namespaces]


def main():
    print("Databases with their own backup (restore to any time between EARLIEST and NEWEST)\n")
    rows = [("NAMESPACE", "DATABASE", "EARLIEST", "LAST BASE BACKUP", "NEWEST (last WAL archived)", "NOTE")]
    rows += databases()
    table(rows)
    print("\nVolume copies from Velero (newest completed backup that includes the namespace)\n")
    table([("NAMESPACE", "NEWEST BACKUP", "BACKUP")] + velero())


if __name__ == "__main__":
    main()
