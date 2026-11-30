# Deployment Guide

## Architecture

Three-tier CI/CD pipeline on GitHub Actions, deploying to Kubernetes clusters.

```
Push to develop  →  build + deploy-staging  (automatic)
Push to staging  →  build + deploy-staging  (automatic)
Push to main     →  build + deploy-staging + deploy-production  (automatic)
```

Each deploy job spins up an ephemeral [kind](https://kind.sigs.k8s.io/) cluster
inside the GitHub Actions runner, deploys the freshly-built image, runs a health
check, then exits. The cluster lives only for that run.

## Required GitHub Secrets

| Secret | Description |
|--------|-------------|
| `KUBECONFIG_DEV` | base64-encoded kubeconfig for dev cluster |
| `KUBECONFIG_STAGING` | base64-encoded kubeconfig for staging cluster |
| `KUBECONFIG_PROD` | base64-encoded kubeconfig for prod cluster |
| `SLACK_WEBHOOK_URL_STAGING` | Slack incoming webhook URL for staging alerts |
| `SLACK_WEBHOOK_URL_PRODUCTION` | Slack incoming webhook URL for production alerts |
| `SMTP_SERVER_STAGING` | SMTP host for staging email alerts |
| `SMTP_PORT_STAGING` | SMTP port (typically 587) |
| `SMTP_USER_STAGING` | SMTP username |
| `SMTP_PASSWORD_STAGING` | SMTP password or app-specific password |
| `ALERT_EMAIL_STAGING` | Recipient address for staging alerts |
| `SMTP_SERVER_PRODUCTION` | SMTP host for production email alerts |
| `SMTP_PORT_PRODUCTION` | SMTP port |
| `SMTP_USER_PRODUCTION` | SMTP username |
| `SMTP_PASSWORD_PRODUCTION` | SMTP password |
| `ALERT_EMAIL_PRODUCTION` | Recipient address for production alerts |

Set secrets via the GitHub UI at **Settings → Secrets → Actions**, or with the CLI:

```bash
gh secret set SLACK_WEBHOOK_URL_STAGING --repo yolandazhong13/ru-ecom-ops
```

## Triggering Deployments

```bash
# Deploy to staging (from develop branch)
git push origin develop

# Deploy to production (from main branch)
git checkout main
git merge develop
git push origin main
```

## Watching a Run

```bash
gh run list --repo yolandazhong13/ru-ecom-ops --branch develop --limit 5
gh run view <run-id> --repo yolandazhong13/ru-ecom-ops
gh run view <run-id> --repo yolandazhong13/ru-ecom-ops --log-failed
```

Or browse: https://github.com/yolandazhong13/ru-ecom-ops/actions

## Pipeline Jobs

### build
- Checks out code, builds Docker image with Buildx, pushes to GHCR.
- Tags: `<branch>`, `<branch>-<sha>`, semantic version tags on tagged commits.
- Runs only on `push` events (not pull requests).

### deploy-staging
- Runs after `build`, on `develop` or `staging` branches.
- Creates a kind cluster named `ru-ecom-staging`.
- Applies `k8s/` manifests, patches deployment image, waits for rollout.
- Smoke-tests `/health` endpoint via port-forward.
- Sends Slack notification on success or failure (requires `SLACK_WEBHOOK_URL_STAGING`).

### deploy-production
- Runs after `build`, on `main` branch only.
- Creates a kind cluster named `ru-ecom-prod`.
- Same flow as staging plus `/api/metrics` check.
- Rolls back automatically on failure.

## Kubernetes Manifests (`k8s/`)

| File | Contents |
|------|----------|
| `namespace.yaml` | `ru-ecom-ops` namespace |
| `deployment.yaml` | App deployment, 3 replicas, pulls from GHCR |
| `service.yaml` | ClusterIP service + LoadBalancer + Ingress + NetworkPolicy + RBAC |
| `pvc.yaml` | PersistentVolumeClaims using `standard` StorageClass (kind-compatible) |
| `configmap.yaml` | Static configuration |
| `secret.yaml` | Placeholder secrets (overwritten by CI from GitHub Secrets) |

## Debugging Failed Deployments

```bash
# Get pod status
kubectl get pods -n ru-ecom-ops -o wide

# See why a pod is not ready
kubectl describe pod <pod-name> -n ru-ecom-ops

# App logs
kubectl logs -l app=ru-ecom-ops -n ru-ecom-ops --tail=100

# Manual health check via port-forward
kubectl port-forward svc/ru-ecom-ops-app 5000:5000 -n ru-ecom-ops
curl http://localhost:5000/health
curl http://localhost:5000/api/metrics

# Roll back a broken deployment
kubectl rollout undo deployment/ru-ecom-ops-app -n ru-ecom-ops
```

## Upgrading to Real Clusters (Step 5)

Replace the kind setup steps in `.github/workflows/deploy.yml` with:

```yaml
- name: Configure kubectl
  run: |
    mkdir -p $HOME/.kube
    echo "${{ secrets.KUBECONFIG_STAGING }}" | base64 -d > $HOME/.kube/config
    chmod 600 $HOME/.kube/config
```

Then update the secrets with kubeconfigs from your cloud provider (EKS, GKE, AKS).

## Helm (Step 6)

A Helm chart skeleton is in `helm/`. To deploy with Helm instead of raw manifests:

```bash
helm upgrade --install ru-ecom-ops helm/ \
  --namespace ru-ecom-ops \
  --create-namespace \
  --set image.repository=ghcr.io/yolandazhong13/ru-ecom-ops \
  --set image.tag=develop
```

## GitOps with ArgoCD (Step 7)

Install ArgoCD and create an Application pointing at this repo's `k8s/` directory:

```yaml
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: ru-ecom-ops
  namespace: argocd
spec:
  project: default
  source:
    repoURL: https://github.com/yolandazhong13/ru-ecom-ops
    targetRevision: main
    path: k8s
  destination:
    server: https://kubernetes.default.svc
    namespace: ru-ecom-ops
  syncPolicy:
    automated:
      prune: true
      selfHeal: true
```
