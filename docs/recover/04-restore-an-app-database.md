# Restore an app's database to an earlier point in time

This page describes how an app's database is restored from its R2 backup to a chosen
moment, and the steps to do it. Use it when an app's data is wrong but the cluster
still works: a bad migration, a dropped table, records removed by mistake.

It is also step 8 of [Recover the cluster](01-recover-the-cluster.md): after a
rebuild, the same method replaces a database's volume copy with its newer R2 copy.
See "Replace a whole database". If the cluster itself is gone, start with that guide,
not this page.

## Design

Each app database with a backup runs on CloudNativePG and has two copies in the
Cloudflare R2 bucket `homelab-db-backups`, in the folder named after the app:

- a **base backup**, a full copy of the database, made on the schedule in the app's
  `backup.r2` block in `k8s/<stack>/<app>/values.yaml`;
- the **WAL archive**, every change since, uploaded continuously.

A restore replays the WAL on top of a base backup and stops at the time you choose.
It works like this:

1. The restore **never happens in place**. You create a second cluster,
   `<app>-restore`, in the app's namespace. It reads the archive and builds its own
   copy of the database up to the chosen time.
2. The live cluster `<app>-database` is **not touched** while this happens. The
   app keeps running on it.
3. The temporary cluster **does not archive**: its manifest has no `plugins`
   section, so it cannot write into, or overwrite, the live archive.
4. Argo CD does **not manage** the temporary cluster. It exists only because you
   created it, and it is removed by deleting it.
5. Data moves back to the live database only by an explicit copy of the tables you
   choose.

The restore reads the credentials from the app's Secret `<app>-secrets`
(`R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`), which the app's `ObjectStore`
`<app>-r2` already uses.

## What must be true

| Requirement | How to check | If it is not true |
|---|---|---|
| `kubectl` points at the real cluster | `kubectl config current-context` prints `k3s-ansible` | Run `make kubeconfig`, then check again |
| The app has a database backup of its own | `kubectl get objectstores.barmancloud.cnpg.io -n <app>` lists `<app>-r2` | The database has no backup. Restore its volume instead (step 6 of [Recover the cluster](01-recover-the-cluster.md)) |
| A base backup has finished | `make backup-status` shows a time under `EARLIEST` for the database | Nothing can be restored yet. Wait for the first scheduled backup, or take one (see [What is backed up](02-what-is-backed-up.md)) |
| The target time is inside the recovery window | See "Recovery window" | Choose a time inside it |
| The app's R2 keys are in Infisical | `kubectl get secret <app>-secrets -n <app>` exists | See [Fix Infisical authentication errors](../operate/04-infisical-auth-errors.md) |

`<app>` is the app's name. It is the namespace and the directory under
`k8s/<stack>/`.

## Recovery window

You can restore to any moment from the **first recoverability point** to the last
WAL file that reached R2. `make backup-status` prints both for every database, under
`EARLIEST` and `NEWEST`. The same values for one database, from its `ObjectStore`
(the Barman plugin keeps them there, not on the Cluster):

```bash
kubectl get objectstore <app>-r2 -n <app> -o "jsonpath=first={.status.serverRecoveryWindow['<app>-database'].firstRecoverabilityPoint}{\"\n\"}last={.status.serverRecoveryWindow['<app>-database'].lastSuccessfulBackupTime}{\"\n\"}"
```

The window is as long as the app's `backup.r2.retention` in its `values.yaml`.
Choose the time just before the damage, in UTC, written as
`2026-11-28T10:42:00+00:00`. A restore to a time outside the window fails.

## Procedure

### 1. Create the temporary cluster

Print the live cluster's settings, and copy its image and storage size. If it has a
`postgresql:` block (the immich database has one, for its vector extension), copy
that block into the manifest too, or the restore cannot start:

```bash
kubectl get cluster <app>-database -n <app> -o yaml | sed -n '/^spec:/,/^status:/p'
```

Create the cluster. Replace `<app>`, the image, the size and the time. The database
name is the app's name for every app that has a backup; check it with
`kubectl get cluster <app>-database -n <app> -o jsonpath='{.spec.bootstrap.initdb.database}'`:

```bash
kubectl apply -n <app> -f - <<'EOF'
apiVersion: postgresql.cnpg.io/v1
kind: Cluster
metadata:
  name: <app>-restore
spec:
  instances: 1
  imageName: ghcr.io/cloudnative-pg/postgresql:18-standard-trixie
  storage:
    size: 10Gi
  bootstrap:
    recovery:
      source: origin
      database: <app>
      owner: app
      recoveryTarget:
        targetTime: "2026-11-28T10:42:00+00:00"
  externalClusters:
    - name: origin
      plugin:
        name: barman-cloud.cloudnative-pg.io
        parameters:
          barmanObjectName: <app>-r2
          serverName: <app>-database
EOF
```

Expect `cluster.postgresql.cnpg.io/<app>-restore created`.

### 2. Wait until it is ready

```bash
kubectl get cluster <app>-restore -n <app> -w
```

Expect `STATUS` to go from `Setting up primary` to `Cluster in healthy state`. A small
database takes a few minutes. Press Ctrl-C when it is healthy.

If it stays on `Setting up primary` for more than 15 minutes, read the reason:

```bash
kubectl logs -n <app> -l cnpg.io/cluster=<app>-restore --all-containers --tail=50
kubectl get pods -n <app> -l cnpg.io/cluster=<app>-restore
```

| What you see | Cause | What to do |
|---|---|---|
| The target time is before the base backup | The time is outside the recovery window | Delete the temporary cluster (step 5) and repeat step 1 with a later time |
| An error about the `ObjectStore` or R2 credentials | The keys in the app's Infisical folder are wrong | See [Fix Infisical authentication errors](../operate/04-infisical-auth-errors.md) |
| A pod stuck `Pending` | No node has the disk or memory | Delete the cluster and repeat step 1 with a smaller `storage.size`, or free resources |

### 3. Check the restored data

```bash
kubectl exec -n <app> <app>-restore-1 -c postgres -- psql -d <app> -c '\dt'
kubectl exec -n <app> <app>-restore-1 -c postgres -- psql -d <app> -c 'select count(*) from <table>;'
```

Expect the app's tables, and the rows you came for. If the data is missing, or the
damage is already in it, delete the temporary cluster (step 5) and repeat step 1
with an earlier time.

### 4. Copy back what you need

Dump only the tables you need from the temporary cluster and load them into the live
one. Writes made to those tables while you copy can be lost, so ask the app's users
to stop first.

```bash
kubectl exec -n <app> <app>-restore-1 -c postgres -- pg_dump -d <app> -Fc -t <table> > /tmp/<table>.dump
ls -l /tmp/<table>.dump
kubectl exec -i -n <app> <app>-database-1 -c postgres -- pg_restore -d <app> --clean --if-exists < /tmp/<table>.dump
rm /tmp/<table>.dump
```

Expect a dump file larger than zero bytes, and `pg_restore` printing nothing or only
notices. An `ERROR:` line means that object was not restored; stop if it is about
the table you wanted. Then repeat the query from step 3 against `<app>-database-1`.

### 5. Delete the temporary cluster

```bash
kubectl delete cluster <app>-restore -n <app>
kubectl get cluster -n <app>
```

Expect `cluster.postgresql.cnpg.io "<app>-restore" deleted`, and then one cluster
left, `<app>-database`. The temporary cluster's volume is deleted with it.

Never delete `<app>-database`. Argo CD owns it, and deleting it removes the live
data.

## Replace a whole database

Use this after a rebuild, or when the whole database is wrong, not just some tables.
It uses the same temporary cluster, and replaces the live database's contents with
the restored ones.

1. Create the temporary cluster as in step 1 of the procedure, but **leave out the
   `recoveryTarget` lines**. It then restores to the end of the archive, the newest
   state in R2. To restore to a time instead, keep the lines, and use the time just
   before the damage.
2. Wait for it, and check it, as in steps 2 and 3.
3. Make sure nothing is writing to the app. After a rebuild this means nobody is
   using it yet. Otherwise ask the users to stop.
4. Dump the whole database from the temporary cluster and load it into the live one:

   ```bash
   kubectl exec -n <app> <app>-restore-1 -c postgres -- pg_dump -d <app> -Fc > /tmp/<app>.dump
   ls -l /tmp/<app>.dump
   kubectl exec -i -n <app> <app>-database-1 -c postgres -- pg_restore -d <app> --clean --if-exists --no-owner < /tmp/<app>.dump
   rm /tmp/<app>.dump
   ```

   Expect a dump file larger than zero bytes, and `pg_restore` printing nothing or
   only notices. An `ERROR:` line means an object was not restored: read it. If it
   names a table the app needs, stop and do not delete the temporary cluster.
5. Check the live data as in step 3 of the procedure, against `<app>-database-1`.
   If the app still shows old data, delete the app's pod (not `<app>-database-1`)
   so it reconnects: `kubectl get pods -n <app>`, then
   `kubectl delete pod <app-pod-name> -n <app>`.
6. Delete the temporary cluster as in step 5 of the procedure.

