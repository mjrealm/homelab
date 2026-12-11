# Make commands cheatsheet

Use this to find the `make` command for what you want to do, and to check that it is
safe to run. Run every command in the Terminal, from the root of the repository.
The commands are defined in `Makefile`, `metal/Makefile` and `k8s/Makefile`. Those
files are the source of truth; to list the targets in the root file, run:

```bash
grep -E '^[a-z-]+:' Makefile
```

:::warning Never run a bare `make`
With no target, `make` runs `metal` and then `bootstrap`. That is the first-day
procedure for a new cluster. Always name the target.
:::

## Before you run a command that touches the cluster

Check which cluster `kubectl` points at:

```bash
kubectl config current-context
```

Expect `k3s-ansible` for the real cluster. The `test-*` commands use their own
kubeconfig and refuse anything that is not a `k3d-` context. If the context is
wrong, run `make kubeconfig`, then check again.

The Makefile puts the project's `.venv` first on `PATH`, so Ansible and Python
come from it. Do not run `ansible-playbook` directly.

## I want to ...

| I want to | Command | Changes the real cluster? |
|---|---|---|
| Set up my Mac for the first time | `make deps` | No |
| Fetch the kubeconfig again | `make kubeconfig` | No |
| Preview the documentation site | `make docs` | No |
| Add a secret for an app | `make infisicalsecret` | No |
| Check backups don't overlap | `make check-backups` | No |
| See how recent each restore can be | `make backup-status` | No |
| Take a database backup now | `make db-backup APP=<app>` | Adds a one-off backup object, outside Git |
| Restore one app's volumes from Velero | `make restore-app APP=<app>` | Adds a one-off restore object, outside Git |
| Check a change does not rename or delete a volume | `make check-pvcs` | No |
| Build the nodes and k3s | `make metal` | Yes (nodes) |
| Install everything on a new cluster | `make bootstrap` | Yes (new cluster only) |
| Repair or re-apply part of a live cluster | `make upgrade TAGS=<tag>` | Yes |
| Set up a new Infisical | `make infisical-setup` | Yes (Infisical) |
| Rebuild after a disaster | `make recover`, then the others in "After a disaster" | Yes |
| Try a change safely | `make test-up` and the other `test-*` commands | No, only a throwaway cluster |

## Workstation

### `make deps`

Installs the tools with Homebrew (`kubectl`, `helm`, `gitleaks`, `node`, `k3d`,
`argocd`, `velero`, OrbStack), the Python environment in `.venv` with Ansible and
pre-commit, and installs the pre-commit hook. Safe to repeat; it skips what is
installed.

- **Expect:** it ends without an error. Then `.venv/bin/ansible --version` prints a
  version.
- **If it fails:** run it again. If a tool is still missing, install that one with
  `brew install <tool>`. Details: [Workstation setup](../prepare/01-workstation-setup.md).

### `make kubeconfig`

Fetches the kubeconfig from the control plane over SSH and merges it into
`~/.kube/config`. It asks for your sudo password (`-K`). Use it when `kubectl`
cannot reach the cluster or the context is missing.

- **Expect:** `kubectl config get-contexts` lists `k3s-ansible`.
- **If it fails:** check you can SSH to the node, then run it again.

### `make docs`

Installs the site's packages and starts a local preview at
<http://localhost:3000/homelab/>. Stop it with Ctrl-C.

- **Expect:** the browser page shows the runbooks, and editing a file under `docs/`
  updates it.

### `make infisicalsecret`

Creates `k8s/<stack>/<app>/templates/infisicalsecret.yaml` from questions: the stack,
the app and the key names. It then prints the lines to put in `values.yaml`. It only
writes a file; it does not touch the cluster and does not create the keys. To skip
the questions:

```bash
make infisicalsecret ARGS="-e stack=apps -e app=<app>"
```

- **Expect:** the new file exists, and the lines to copy are printed.
- **Then:** add the keys in Infisical yourself. See
  [Add an app's secrets](03-add-app-secrets.md).

### `make check-backups`

Fails when a database backup could overlap Velero's Longhorn snapshots, and prints
every backup time. CI runs it on each push.

- **Expect:** the last line starts with `ok:`.
- **If it prints `FAIL:`:** it names the two backups that are too close. Move one in
  its `values.yaml`. See [Backup schedule](../recover/03-backup-schedule.md).
- **It needs the project's Python environment** (`.venv`, with PyYAML), which `make deps`
  creates. The Makefile uses it automatically.
- **If it prints `ModuleNotFoundError: No module named 'yaml'`:** the environment is
  missing or out of date. Run `make deps`, then run the command again.

### `make backup-status`

Prints, for every database with its own backup, the earliest and newest time you can
restore to, and for every other app namespace the newest Velero backup that includes
it. It only reads from the cluster, so it needs `kubectl` pointed at `k3s-ansible`.

- **Expect:** two tables. A `-` under `EARLIEST` means that database has no base
  backup yet. Details and what each column means:
  [What is backed up](../recover/02-what-is-backed-up.md).

### `make check-pvcs`

Renders every chart you changed on `main` and on your branch, and fails when an app
loses a volume and gains another. That is the sign of a rename: Argo CD would create an
empty volume and delete the old one with its data. CI runs it on every pull request.
It needs `helm` (installed by `make deps`) and the project's Python environment. It only
reads Git and renders charts, so it never touches the cluster.

Run it in the Terminal from the repo root, after rebasing your branch on the latest
`main`. To compare against another commit, add `ARGS="--base <ref>"`.

```bash
make check-pvcs
```

- **Expect:** `ok: no volume is renamed or replaced`, or `ok: no chart under k8s/ changed`.
  A line `note ... volume(s) removed: ...` means that volume's data is deleted when the
  change merges. Check that is what you intend, and say so in the pull request.
- **If it prints `FAIL`:** it names the volumes that disappear and the ones that appear.
  Keep the old name: for an app-template chart add `suffix: <old identifier>` (or
  `existingClaim: <old name>`) to the volume that stays, then run it again.
- **If the change is really intended:** add a line `<app>/<pvc-name>` with a comment saying
  why to `scripts/check-pvcs.allow`.
- **If it fails on an app you did not change:** your branch is behind `main`. Rebase it and
  run the command again.

### `make db-backup APP=<app>`

Takes a database base backup to R2 now and waits for it. `<app>` is the app's name,
the same as its namespace and its folder under `k8s/`, for example `hindsight`. It
only works for an app whose database runs on CloudNativePG with an R2 backup. Use it
right after adding a backup, before an upgrade or a risky change, or when
`make backup-status` shows `-` under `EARLIEST`. It needs `kubectl` pointed at
`k3s-ansible`. Git does not change: it creates a one-off backup object in the app's
namespace that Argo CD does not manage.

```bash
make db-backup APP=hindsight
```

- **Expect:** `Created <app>-manual-<date>-<time>`, then `started`, then
  `Done. Backup ... finished at ...`. A small database takes under a minute. Then run
  `make backup-status`: the database shows a time under `LAST BASE BACKUP`.
- **If it prints `no CloudNativePG database`:** the app name is wrong, or its
  database is not on CloudNativePG yet.
- **If it prints `has no R2 backup`:** that app's database is not backed up to R2, so
  there is nothing to take.
- **If it prints `failed:` or `still ... after 15 minutes`:** it prints the reason or
  the command to read it. A common cause is missing R2 keys. See
  [Fix Infisical authentication errors](04-infisical-auth-errors.md).

### `make restore-app APP=<app>`

Restores one app's namespace, with its volumes, from a Velero backup. `<app>` is the
app's name, the same as its namespace and its folder under `k8s/`, for example
`karakeep`. Use it when an app lost its data. It needs `kubectl` pointed at
`k3s-ansible` and the Longhorn backups on the NAS. The restore is as old as the backup,
so anything written after the backup is lost. A database that has its own backup is
restored separately: [Restore an app's database](../recover/04-restore-an-app-database.md).

Velero skips objects that already exist, so the app's volumes and workloads must be gone
first.
Do these in order:

1. **Choose the backup.** In Terminal, run `make restore-app APP=<app> ARGS=--list`.
   Expect the Completed backups that include the app, newest first. Skip this to use
   the newest one.
2. **Remove the app.** Open a pull request that deletes `k8s/<stack>/<app>` and merge
   it. Argo CD then deletes the app's workloads and its current volumes. It leaves the
   empty namespace behind, which is fine. Wait until
   `kubectl get pvc,deployments -n <app>` says `No resources found`.
3. **Restore.** Run `make restore-app APP=<app>`, or add `BACKUP=<name>` for an older
   backup. It prints the app, the backup and its age, then asks you to type the app's
   name. Use `ARGS=--dry-run` to see that without changing anything, or `ARGS=--yes` to
   skip the question.
4. **Check.** Expect `Completed`, then a table of the app's volumes with status
   `Bound`. Longhorn fills each volume from the NAS, which can take a while for large
   volumes.
5. **Put the app back.** Open a pull request that reverts step 2. Argo CD takes over
   the restored objects.

- **If it prints `namespace '<app>' still has objects`:** step 2 is not finished. Wait
  for them to go, or check that the removal pull request was merged.
- **If it prints `no Completed Velero backup includes`:** the app is not in any
  backup. Daily backups cover only the namespaces under `daily-backup` in
  `k8s/system/velero/values.yaml`. The biweekly and monthly backups cover every
  namespace.
- **If the restore ends `PartiallyFailed`:** read the reason with
  `velero restore describe <app>-restore-<date>-<time> --details`.

## Build a new cluster

Do these once, in order, for a cluster that has nothing installed. The full
procedure is [Install the cluster](../build/01-cluster-install.md).

### `make metal`

Provisions the nodes with Ansible and installs k3s. It first checks that SSH
access to the nodes works, and asks for your sudo password. Safe to repeat. It
also holds the operating system and k3s settings, so run it after changing those.

- **Expect:** `PLAY RECAP` with `failed=0`.

### `make bootstrap`

Installs cert-manager, Longhorn, the Infisical stack and Argo CD on a **new**
cluster. It refuses to run if the cluster already has Argo CD, Infisical,
cert-manager or Longhorn.

- **Expect:** it prints the cluster it will touch and asks `y`. It ends with
  `PLAY RECAP` and `failed=0`.
- **If it stops half-way:** do not re-run it. Run `make upgrade TAGS=<tag>` for the
  part that failed. See [Which playbook do I run?](01-overview.md).

### `make infisical-setup`

On a brand-new Infisical, creates the admin, the `dr-admin` identity, one project
and one machine identity per stack, through its API. Extra options go in `ARGS`:
`ARGS="--org <name>"` names the organization, and `ARGS="--port-forward"` reaches
Infisical through a `kubectl` tunnel when there is no ingress yet.

- **Expect:** it prints what it created and writes the new identity IDs into
  `scripts/infisicalsecret/stacks.yml`. Commit that file.
- **Details:** [Set up Infisical](../build/02-infisical-setup.md).

## Change a live cluster

### `make upgrade TAGS=<tag>`

Re-runs one part of the bootstrap playbook on a live cluster. `TAGS` is required.
The tags are:

| Tag | Use it to |
|---|---|
| `root` | Re-apply the root chart (the Argo CD projects and ApplicationSets) |
| `argocd` | Repair or upgrade Argo CD |
| `aws-credentials` | Rotate the AWS key used for Infisical's backup |

Without `TAGS` it stops and lists them.

- **Expect:** `PLAY RECAP` with `failed=0`.
- **Details:** [Upgrade or extend a live cluster](02-upgrade.md).

### `make apply-root`

Shorthand for `make upgrade TAGS=root`. Run it only after you change
`k8s/bootstrap/charts/root`.

## After a disaster

Use these only to rebuild a cluster that was lost, in this order, with the steps
and checks in [Recover the cluster](../recover/01-recover-the-cluster.md).
`make recover` refuses to run on a cluster that is in use.

| Command | What it does |
|---|---|
| `make recover` | Restores Infisical from its backup, installs Argo CD and starts only the `system` stack |
| `make recover-ca` | Points Infisical's stack identities at the new cluster's certificate authority |
| `make recover-stage STAGE=platform` | Adds the `platform` stack once the volumes are restored |
| `make recover-stage STAGE=all` | Adds every other stack |

`make recover-stage` stops unless `STAGE` is `platform` or `all`.

## Test on a throwaway cluster

These need Docker (OrbStack, installed by `make deps`). They run on a local `k3d`
cluster with its own kubeconfig in `.test/`, and refuse to touch the real cluster.
Details: [Try a change on a throwaway cluster](05-test-cluster.md).

| Command | What it does |
|---|---|
| `make test-up` | Creates the test cluster |
| `make test-status` | Shows whether it exists and is healthy |
| `make test-bootstrap` | Runs the bootstrap playbook on it. Stops with `No test cluster` if you have not run `make test-up` |
| `make test-recover` | Runs the recovery playbook on it |
| `make test-dr` | Rehearses a whole disaster recovery on throwaway clusters |
| `make test-down` | Deletes the test cluster |

- **Start clean:** run `make test-down`, then `make test-up`.

## Commands that live in `metal/`

`make -C metal ssh-access` checks and sets up SSH access to the nodes. `make metal`
runs it for you, so you rarely need it alone.
