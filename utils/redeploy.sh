#!/usr/bin/env bash
# usage: utils/redeploy.sh <rings> <nodes per ring> [--no-logs]
#
# Builds the server image locally and deploys the sensornode StatefulSet with it.
# Nothing is pushed to a registry.
#
# If a k3d cluster exists, the image is loaded into it directly.
# For other clusters, the image is only built on this machine. Make it available to
# the cluster yourself (push to a registry it can reach and set IMAGE_NAME to that name).
#
# Environment overrides:
#   IMAGE_NAME   image name without tag      (default: sensordissys-server)
#   TAG          image tag                   (default: git commit, plus -dirty if the tree has changes)
#   K3D_CLUSTER  k3d cluster to load into    (default: sensornet)
set -eo pipefail
cd "$(dirname "$0")/.."

IMAGE_NAME=${IMAGE_NAME:-sensordissys-server}
K3D_CLUSTER=${K3D_CLUSTER:-sensornet}

if [[ -z "${TAG:-}" ]]; then
  TAG=$(git rev-parse --short HEAD)
  # if-conditions are exempt from set -e; a bare "[[ ]] && echo" would exit silently on a clean tree.
  if [[ -n "$(git status --porcelain)" ]]; then
    TAG="$TAG-dirty"
  fi
fi
FULL_IMAGE="$IMAGE_NAME:$TAG"
echo "Using image $FULL_IMAGE"

docker build -t "$FULL_IMAGE" -f Dockerfile.server .

if k3d cluster list "$K3D_CLUSTER" >/dev/null 2>&1; then
  k3d image import "$FULL_IMAGE" -c "$K3D_CLUSTER"
else
  echo "warning: no k3d cluster '$K3D_CLUSTER' found; the image was built locally only." >&2
  echo "         The cluster must be able to pull $FULL_IMAGE, or the rollout will time out." >&2
fi

python3 utils/generate_topology.py "$1" "$2" |
kubectl create configmap swarm-topology --from-file=topology.txt=/dev/stdin \
 -o yaml --dry-run=client | kubectl apply -f -

kubectl delete statefulset sensornode --ignore-not-found=true --cascade=foreground
# Point the image line at the image built above, whatever registry or name is in the manifest.
sed -E "s|^( *)image: .*sensordissys-server:.*$|\1image: $FULL_IMAGE|" statefulset.yaml | kubectl apply -f -
kubectl scale statefulset sensornode --replicas=$(( $1 * $2 ))
kubectl rollout status statefulset sensornode --timeout=180s
[[ "${3:-}" == "--no-logs" ]] || kubectl logs -l app=sensornode --prefix -f --max-log-requests=100

# remember to chmod +x utils/redeploy.sh
