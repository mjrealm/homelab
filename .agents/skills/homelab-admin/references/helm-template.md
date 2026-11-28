# Helm Chart Guide

## Structure
```
<app-name>/
├── Chart.yaml
├── values.yaml
└── templates/
    ├── infisicalsecret.yaml
    ├── *.yaml
```

## Structure Details
### Chart.yaml
- This file contains the metadata for the Helm chart.
- It is used to identify the chart and its version.
- It follows ArgoCD's App of Apps pattern.
- The dependencies section contains the actual applications to be deployed.
- Always check the latest version of the chart in the official repository.

### values.yaml
- This file contains the custom configuration values for the Helm chart.
- Since it follows the App of Apps pattern, each top level key in this file corresponds to an application to be deployed.
- The key corresponds to the name defined in `Chart.yaml` dependencies section.

### Secrets
Secrets live in Infisical, never in Git, the chart or `values.yaml`. There is no sops, age, helm-secrets, `secrets.yaml` or `secrets.dec.yaml`. The full rules are in "Secrets" in `AGENTS.md`; the procedure is:

1. **Create the `InfisicalSecret`.** Run `make infisicalsecret` (add `ARGS="-e stack=apps -e app=<app>"` to skip the questions). It writes `templates/infisicalsecret.yaml`, fills in the project, machine identity and service account for the stack, and prints the `values.yaml` lines. Or copy a recent one, for example `k8s/apps/immich/templates/infisicalsecret.yaml`. Identity IDs are in `scripts/infisicalsecret/stacks.yml`.
2. **Know where the keys go.** One Infisical project per stack (`apps`, `platform`, `system`, `ai`), environment `prod`, folder `/<app>`. The operator creates the Secret `<app>-secrets` in the app's namespace.
3. **Reference the Secret** from `values.yaml` with `envFrom`, `secretKeyRef` or `existingSecret`. For `bjw-s` app-template, `env` and `envFrom` go under `controllers.<name>.containers.<container>`.
4. **Reload on change.** Add `secrets.infisical.com/auto-reload: "true"` to the controller's `annotations`, so the pod restarts when a key changes.
5. **Compose values from several keys** (a database URL, for example) with `template.data` in the `InfisicalSecret`. Escape the Go template for Helm: ``{{ `{{ .KEY.Value }}` }}``. See `k8s/apps/docuseal/templates/infisicalsecret.yaml`.
6. **Only secrets go in Infisical.** Hostnames, ports and other non-secret settings stay in `values.yaml`. LAN IPs, personal emails, client IDs, client secrets and R2 keys go in Infisical.
7. **You can't add keys yourself, and you never ask the user to paste a secret into the chat.** List every key in the PR as project, path and key name, and say they must exist before the merge, or the pod waits in `CreateContainerConfigError`.
8. **Never bypass the secret scan.** gitleaks runs as a pre-commit hook and in CI. Don't use `--no-verify`.

### templates/
- This directory contains any custom manifests for the chart.

## Chart Creation Guidelines
- Always use official charts if available. Only use the documentation as source of truth.
- If no official chart is available, create a new chart following Helm app template below.
- Prefer using persistent volumes over temporary storage.
- Avoid using NodePort services. Use LoadBalancer instead.
- Prefer using Ingress over LoadBalancer.
- Explicitly define image tags. Do not use :latest.
- Always expose the image tag in `values.yaml` for renovate patching.

## Helm App Template
Use [bjw-s Helm Charts](https://bjw-s-labs.github.io/helm-charts/docs/app-template/) as a template for creating new charts where official charts are not available.

### When to use
- When no official chart is available for an application
- When the official chart is not maintained or updated frequently
- When the container image is available
- When a docker-compose file is available. You can configure multiple containers in one chart.

### Example
#### Chart.yaml
```yaml
---
apiVersion: v2
name: media-stack
version: 1.0.0
dependencies:
  - name: app-template
    repository: https://bjw-s-labs.github.io/helm-charts
    version: 5.3.0

---
```

#### values.yaml
```yaml
---
app-template:
    controllers:
        filebrowser:
            replicas: 1
            strategy: Recreate
            containers:
                filebrowser:
                    image:
                        repository: ghcr.io/gtsteffaniak/filebrowser
                        tag: 1.3.0-beta-slim
        sonarr:
            replicas: 1
            strategy: Recreate
            containers:
                sonarr:
                    image:
                        repository: lscr.io/linuxserver/sonarr
                        tag: 4.0.16
    service:
        filebrowser:
            controller: filebrowser
            ports:
                http:
                    port: 80
        sonarr:
            controller: sonarr
            ports:
                http:
                    port: 8989
    persistence:
        config:
            enabled: true
            type: persistentVolumeClaim
            accessMode: ReadWriteOnce
            size: 4Gi
            advancedMounts:
                sonarr:
                    sonarr:
                        - path: /config # Refer to the volumes of the container
                          subPath: sonarr
                filebrowser:
                    filebrowser:
                        - path: /home/filebrowser/data/config.yaml
                          subPath: config.yaml
                          readOnly: false
```

#### Volume names (do not rename a volume by accident)
app-template names each PVC `<release>-<identifier>` when the chart has more than one `persistence` entry, and just `<release>` when it has only one. So removing one of two entries (for example the old Postgres volume) renames the other. Argo CD then creates an empty volume and prunes the old one, and the storage class deletes it with its data. This destroyed n8n's data volume once.

- To keep the old name, set `suffix: <identifier>` on the surviving entry (for example `suffix: data` keeps `<release>-data`), or use `existingClaim: <old name>`.
- Run `make check-pvcs` before opening the PR. It renders every changed chart on `main` and on your branch and fails when a volume disappears while another appears. A volume that only disappears is a notice: say in the PR that its data is deleted when it merges.
- Accepted exceptions go in `scripts/check-pvcs.allow` (`app/pvc-name`, with a comment saying why).
