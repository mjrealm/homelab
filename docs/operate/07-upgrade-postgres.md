# Update PostgreSQL for the databases

This page describes how the PostgreSQL version of every app database is pinned and
updated, and the steps to take when an update arrives. Every app database runs on
CloudNativePG. Their PostgreSQL version changes only when you decide it does.

## Design

- **One pinned version per app.** Each database's image is set in the app's
  `k8s/<stack>/<app>/values.yaml`, under `database.image` (`repository` and `tag`). The tag
  is a minor version with the suffix `-standard-trixie`, never a floating tag like
  `18-standard-trixie`. Infisical's database is the same, in
  `k8s/bootstrap/charts/infisical/values.yaml`. Each app can move on its own.
- **Updates arrive as one Renovate pull request**, named *CloudNativePG PostgreSQL*, that
  changes every database's tag together. The rules are the last entries of
  `packageRules` in `renovate.json`:
  - It is never merged automatically.
  - It is created once a quarter, in the third week of February, May, August and
    November. PostgreSQL ships its minor releases, which are mostly security fixes, in
    those months.
  - For an urgent security release, open the **Dependency Dashboard** issue on GitHub
    and tick the box for the *CloudNativePG PostgreSQL* group. Renovate then creates the
    pull request at once.
  - Renovate never proposes a new **major** version. Going from one major to the next
    (18 to 19, for example) is a planned migration that this page does not cover.
- **A tag change restarts the database.** CloudNativePG compares the image name, so every
  database in the pull request restarts once, even when the image is the same. The restart
  works like this:
  - PostgreSQL first waits up to 180 seconds (`smartShutdownTimeout` in the Cluster, the
    CloudNativePG default) for the apps that are connected to disconnect, and refuses new
    connections meanwhile. An app with open connections therefore takes about 3.5
    minutes in total; an app with none restarts at once.
  - The database pod itself is back, ready, about 20 seconds after it starts.
  - Argo CD shows the app as *Degraded* while its database pod is not ready.
  - Every database in the pull request restarts at about the same time.

## What must be true

| Requirement | How to check | If it is not true |
|---|---|---|
| `kubectl` points at the real cluster | `kubectl config current-context` prints `k3s-ansible` | Run `make kubeconfig`, then check again |
| Every database is healthy before you start | `kubectl get cluster -A` shows `Cluster in healthy state` in every row | Fix that first. See [Restore an app's database](../recover/04-restore-an-app-database.md) if one is damaged |
| Each important database has a fresh base backup | `make backup-status` shows a recent time under `LAST BASE BACKUP` for it | Run `make db-backup APP=<app>` for it, then check again |
| It is a quiet moment | You are not using the apps | Wait. The apps are unavailable for a few minutes |

## Procedure

Do these in the Terminal, from the root of the repository, except step 1 and step 4.

### 1. Review the pull request (GitHub)

Open the pull request named *CloudNativePG PostgreSQL*. Each changed `values.yaml` shows a
new tag, for example `18.8-standard-trixie`. Read the PostgreSQL release notes for that
version at <https://www.postgresql.org/docs/release/>. If they warn about something your
apps use, wait.

### 2. Check the starting point

```bash
kubectl get cluster -A
make backup-status
```

Expect every row of the first command to say `Cluster in healthy state`, and a recent time
for every database in the second.

### 3. Take fresh backups of the important databases

```bash
make db-backup APP=<app>
```

Run it for each app whose data you cannot lose, one command per app. Expect
`Done. Backup ... finished at ...` for each.

### 4. Merge the pull request (GitHub)

Merge it. Argo CD applies it within a few minutes, and the databases restart.

### 5. Wait for every database to be healthy

```bash
kubectl get cluster -A
```

Run it every minute or so. Expect every row to go back to `Cluster in healthy state`,
usually within 4 minutes of the pods restarting. While the restart runs, some rows say
`Primary instance is being restarted without a switchover`; that is normal. If a row is
still not healthy after 10 minutes, read why:

```bash
kubectl describe cluster <app>-database -n <app>
kubectl logs -n <app> <app>-database-1 -c postgres --tail=50
```

### 6. Check the version and the apps

```bash
kubectl get cluster -A -o 'custom-columns=NAMESPACE:.metadata.namespace,NAME:.metadata.name,IMAGE:.status.image'
kubectl get applications -n argocd
```

Expect every `IMAGE` to end with the new tag, and every application to be `Synced` and
`Healthy`. Open two or three apps and check that they work. If an app is still
*Degraded* after its database is healthy, restart the app (`kubectl rollout restart
deploy/<name> -n <namespace>`) and check again.

## If an update goes wrong

Revert the pull request on GitHub and merge the revert. Argo CD puts the previous tag back
and the databases restart again, the same way. A minor version of PostgreSQL keeps the
data format of its major version, so the previous minor version can normally read the data.
If a database still does not start, restore it from its R2 backup with
[Restore an app's database](../recover/04-restore-an-app-database.md).

## Add a new database

Set `database.image` in the app's `values.yaml` to the same tag the other apps use, and
read it in `templates/postgres.yaml` as
`imageName: {{ .Values.database.image.repository }}:{{ .Values.database.image.tag }}`.
Renovate then includes the new database in the next pull request.
