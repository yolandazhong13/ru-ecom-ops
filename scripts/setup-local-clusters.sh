#!/usr/bin/env bash
# setup-local-clusters.sh
# Creates 3 local kind clusters (dev, staging, prod) and updates GitHub secrets.
# Prerequisites: Docker Desktop running, kind/kubectl/helm in PATH or ~/bin

set -euo pipefail

REPO="yolandazhong13/ru-ecom-ops"
KIND=~/bin/kind
KUBECTL=~/bin/kubectl
HELM=~/bin/helm

export PATH="$HOME/bin:$PATH"

echo "=== Checking prerequisites ==="
$KIND version
$KUBECTL version --client
$HELM version --short
docker info --format "Docker {{.ServerVersion}}" 2>/dev/null || { echo "ERROR: Docker is not running. Start Docker Desktop first."; exit 1; }

echo ""
echo "=== Creating kind clusters ==="

for ENV in dev staging prod; do
  if $KIND get clusters 2>/dev/null | grep -q "^ru-ecom-${ENV}$"; then
    echo "Cluster ru-ecom-${ENV} already exists, skipping"
  else
    echo "Creating cluster: ru-ecom-${ENV}"
    $KIND create cluster --name "ru-ecom-${ENV}" --wait 60s
  fi
done

echo ""
echo "=== Exporting kubeconfigs ==="

for ENV in dev staging prod; do
  KUBECONFIG_PATH="/tmp/kubeconfig-${ENV}-kind.yaml"
  $KIND get kubeconfig --name "ru-ecom-${ENV}" > "$KUBECONFIG_PATH"
  echo "Exported: $KUBECONFIG_PATH"
done

echo ""
echo "=== Verifying cluster connectivity ==="

for ENV in dev staging prod; do
  KUBECONFIG="/tmp/kubeconfig-${ENV}-kind.yaml" $KUBECTL cluster-info --context "kind-ru-ecom-${ENV}" 2>&1 | head -1
done

echo ""
echo "=== Encoding and uploading GitHub secrets ==="

for ENV in dev staging prod; do
  SECRET_NAME="KUBECONFIG_$(echo $ENV | tr '[:lower:]' '[:upper:]')"
  base64 -b 0 -i "/tmp/kubeconfig-${ENV}-kind.yaml" > "/tmp/kubeconfig-${ENV}-b64.txt"
  gh secret set "$SECRET_NAME" < "/tmp/kubeconfig-${ENV}-b64.txt"
  echo "Updated secret: $SECRET_NAME"
done

echo ""
echo "=== Done! ==="
echo ""
echo "Next: trigger a dev deployment"
echo "  cd \"/Users/zhongsiyuan/AI任務/ru-ecom-ops\""
echo "  git checkout develop"
echo "  git commit --allow-empty -m 'ci: trigger dev deployment with real cluster'"
echo "  git push origin develop"
