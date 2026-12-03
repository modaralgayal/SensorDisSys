#!/usr/bin/env bash
# usage: utils/redeploy.sh <rings> <nodes per ring> [--no-logs]
# Builds the server image, pushes it to Docker Hub, and redeploys the
# sensornode StatefulSet pointing at that exact tag.
# Override the tag with TAG=... ; default is the current git commit
# (suffixed with -dirty when the working tree has uncommitted changes).
set -eo pipefail
cd "$(dirname "$0")/.."

IMAGE=modaralgayal/sensordissys-server
if [[ -z "${TAG:-}" ]]; then
  TAG=$(git rev-parse --short HEAD)
  # if-conditions are exempt from set -e; a bare "[[ ]] && echo" would exit silently on a clean tree.
  if [[ -n "$(git status --porcelain)" ]]; then
    TAG="$TAG-dirty"
  fi
fi
FULL_IMAGE="$IMAGE:$TAG"
echo "Using image $FULL_IMAGE"

docker build -t "$FULL_IMAGE" -f Dockerfile.server .
docker push "$FULL_IMAGE"

# The k3d node may be unable to reach Docker Hub, so also load the image we just
# built straight into the local cluster. Pods use IfNotPresent, so they use this copy.
if k3d cluster list sensornet >/dev/null 2>&1; then
  k3d image import "$FULL_IMAGE" -c sensornet
fi

python3 utils/generate_topology.py "$1" "$2" |
kubectl create configmap swarm-topology --from-file=topology.txt=/dev/stdin \
 -o yaml --dry-run=client | kubectl apply -f -

kubectl delete statefulset sensornode --ignore-not-found=true --cascade=foreground
sed "s|image: $IMAGE:.*|image: $FULL_IMAGE|" statefulset.yaml | kubectl apply -f -
kubectl scale statefulset sensornode --replicas=$(( $1 * $2 ))
kubectl rollout status statefulset sensornode --timeout=180s
[[ "${3:-}" == "--no-logs" ]] || kubectl logs -l app=sensornode --prefix -f --max-log-requests=100

# remember to chmod +x utils/redeploy.sh
