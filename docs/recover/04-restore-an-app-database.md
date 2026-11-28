# Restore an app's database to an earlier point in time

Use this when an app's data is wrong but the cluster still works: a bad migration,
a deleted table, or a user who removed the wrong records. You restore a copy of the
database as it was at a chosen time into a temporary cluster, look at it, and copy
back only what you need. The live database is never touched until the last step.

Do not use this when the cluster is gone. For that, use
[Recover the cluster](01-recover-the-cluster.md).

:::danger Read this first: what is tested
This page is written from the configuration and from the Infisical restore, which
`make test-dr` does test. Restoring an **app** database from the R2 backup has not
been run end to end. Read each step's expected result, stop when reality differs,
and do the drill in "Check the procedure" once, on an app you can afford to lose.
:::

## What you need

- A terminal on your Mac with the repository checked out and `kubectl` pointing at
  the cluster. Check:

  ```bash
  kubectl config current-context
  ```

  Expect `k3s-ansible`. If not, run `make kubeconfig` and check again.
- The app's name, written `<app>` below. It is the namespace and the directory under
  `k8s/<stack>/`.
- The app must have a database backup of its own. Only databases with a Barman
  `ObjectStore` do. Check:

  ```bash
  kubectl get objectstores.barmancloud.cnpg.io -n <app>
  ```

  Expect one row named `<app>-r2`. If it says `No resources found`, the database has
  no backup to restore from. Stop: restore the volume instead, with step 6 of
  [Recover the cluster](01-recover-the-cluster.md).

## 1. Find the time you can restore to

```bash
kubectl get cluster <app>-database -n <app> \
  -o jsonpath='first={.status.firstRecoverabilityPoint}{"\n"}last={.status.lastSuccessfulBackup}{"\n"}'
```

Expect two timestamps. You can restore to any moment between `first` and now. The
window is as long as the app's `backup.r2.retention` in `k8s/<stack>/<app>/values.yaml`.
Choose the time just **before** the damage, in UTC. Write it as
`2026-11-28T10:42:00+00:00`.

If `first` is empty, no base backup has finished yet. Stop: there is nothing to
restore from.

## 2. Start a temporary cluster from the backup

You create a second, empty-looking cluster that fills itself from R2 up to your
time. It does not write backups, so it cannot overwrite the archive.

1. Print the live cluster's settings, to copy the image and any extra settings:

   ```bash
   kubectl get cluster <app>-database -n <app> -o yaml | sed -n '/^spec:/,/^status:/p'
   ```

   Note `imageName`, `storage.size` and, if it has one, the `postgresql:` block (the
   immich database has one, for its vector extension). Copy that block into the
   manifest below, or the restore fails to start.

2. Create the temporary cluster. Replace `<app>`, the image, the size and the time.
   The database name is the app's name for every app that has a backup today. Check
   it with `kubectl get cluster <app>-database -n <app> -o jsonpath='{.spec.bootstrap.initdb.database}'`:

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

   Expect `cluster.postgresql.cnpg.io/<app>-restore created`. This cluster is not
   managed by Argo CD, so Git does not need to change.

3. Wait until it is ready. A small database takes a few minutes; a large one takes
   longer:

   ```bash
   kubectl get cluster <app>-restore -n <app> -w
   ```

   Expect `STATUS` to go through `Setting up primary` to `Cluster in healthy state`.
   Press Ctrl-C when it does.

   If it stays on `Setting up primary` for more than 15 minutes, read why:

   ```bash
   kubectl logs -n <app> -l cnpg.io/cluster=<app>-restore --all-containers --tail=50
   kubectl get pods -n <app> -l cnpg.io/cluster=<app>-restore
   ```

   A message about the target time being before the base backup means your time is
   outside the window: go back to step 1. A message about the `ObjectStore` or R2
   credentials means the keys in the app's Infisical folder are wrong: see
   [Fix Infisical authentication errors](../operate/04-infisical-auth-errors.md).
   A pod stuck `Pending` means no node has the disk space or memory: retry with a
   smaller `storage.size`, or free resources first.

## 3. Check the restored data

```bash
kubectl exec -n <app> <app>-restore-1 -c postgres -- \
  psql -d <app> -c '\dt'
```

Expect the app's tables. Then check the data you came for, with a query that
shows it. For example, to count rows in a table:

```bash
kubectl exec -n <app> <app>-restore-1 -c postgres -- \
  psql -d <app> -c 'select count(*) from <table>;'
```

If the data is not there, or the damage is already in it, restore again to an
earlier time: delete the temporary cluster (step 5), and repeat step 2 with a
new time.

## 4. Copy back what you need

Dump only the tables you need from the temporary cluster, and load them into the
live one. Stop the app first so nothing writes while you load:

1. Ask the owner of the app to stop using it, or accept that writes made during the
   copy can be lost.
2. Dump to a file on your Mac:

   ```bash
   kubectl exec -n <app> <app>-restore-1 -c postgres -- \
     pg_dump -d <app> -Fc -t <table> > /tmp/<table>.dump
   ls -l /tmp/<table>.dump
   ```

   Expect a file larger than zero bytes.
3. Load it into the live database, replacing the table:

   ```bash
   kubectl exec -i -n <app> <app>-database-1 -c postgres -- \
     pg_restore -d <app> --clean --if-exists < /tmp/<table>.dump
   ```

   Expect no output, or only notices. An `ERROR:` line means that object was not
   restored: read it, and stop if it is about the table you wanted.
4. Check the live data with the query from step 3, pointed at `<app>-database-1`.
5. Delete the dump: `rm /tmp/<table>.dump`.

This page restores tables or rows. To replace a whole database, restore its volume
with step 6 of [Recover the cluster](01-recover-the-cluster.md); that copy is only as
new as the last Velero backup.

## 5. Delete the temporary cluster

```bash
kubectl delete cluster <app>-restore -n <app>
```

Expect `cluster.postgresql.cnpg.io "<app>-restore" deleted`. Its volume is deleted
with it. Check that only the live cluster is left:

```bash
kubectl get cluster -n <app>
```

Expect one row, `<app>-database`.

Deleting this temporary cluster is safe because Argo CD does not manage it. Never
delete `<app>-database`: Argo CD owns it, and deleting it removes the live data.

## Check the procedure

Do this once, on an app you can afford to lose, before you need it:

1. Run steps 1 to 3 for a time a few hours ago.
2. Confirm a table has the rows you expect for that time.
3. Run step 5.
4. Write down how long it took and what you had to change on this page.

Record the date you did it in the box at the top of this page.
