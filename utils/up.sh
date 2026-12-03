#!/usr/bin/env bash
# usage: utils/up.sh preset <rings> <nodes per ring> [--viz]
#        utils/up.sh dynamic [--viz]
#
# Builds the server image locally and starts the swarm with it. Nothing is pushed to a registry.
#   preset   starts the connection server and rings * nodes per ring nodes, which join one by one
#   dynamic  starts only the connection server, add nodes with utils/add-node.sh
#   --viz    afterwards, follows the node logs into the live plot convergence.html
#            (Ctrl-C stops the plot, the swarm keeps running)
# Whatever was deployed before is removed first (utils/down.sh).
#
# If k3d is installed, the k3d cluster is created when it doesn't exist yet, and the image
# is loaded into it directly. For other clusters, the image is only built on this machine.
# Make it available to the cluster yourself (push to a registry it can reach and set
# IMAGE_NAME to that name).
#
# Environment overrides:
#   NODES_PER_RING  ring size in dynamic mode   (default: 4)
#   IMAGE_NAME      image name without tag      (default: sensordissys-server)
#   TAG             image tag                   (default: git commit, plus -dirty if the tree has changes)
#   K3D_CLUSTER     k3d cluster to load into    (default: sensornet)
set -eo pipefail
cd "$(dirname "$0")/.."

case "$1" in
  preset)
    PER_RING=$3
    REPLICAS=$(( $2 * $3 ))
    VIZ=$4
    ;;
  dynamic)
    PER_RING=${NODES_PER_RING:-4}
    REPLICAS=0
    VIZ=$2
    ;;
  *)
    echo "usage: utils/up.sh preset <rings> <nodes per ring> [--viz] | dynamic [--viz]" >&2
    exit 1
    ;;
esac

IMAGE_NAME=${IMAGE_NAME:-sensordissys-server}
K3D_CLUSTER=${K3D_CLUSTER:-sensornet}

# Create the local k3d cluster if it doesn't exist yet. It is kept between runs,
# utils/down.sh --cluster deletes it.
if command -v k3d >/dev/null && ! k3d cluster list "$K3D_CLUSTER" >/dev/null 2>&1; then
  k3d cluster create "$K3D_CLUSTER"
fi
if ! kubectl cluster-info >/dev/null 2>&1; then
  echo "error: no cluster reachable with kubectl. Install k3d, or point kubectl at a cluster." >&2
  exit 1
fi

if [[ -z "${TAG:-}" ]]; then
  TAG=$(git rev-parse --short HEAD)
  # if-conditions are exempt from set -e; a bare "[[ ]] && echo" would exit silently on a clean tree.
  if [[ -n "$(git status --porcelain)" ]]; then
    TAG="$TAG-dirty"
  fi
fi
FULL_IMAGE="$IMAGE_NAME:$TAG"
echo "Using image $FULL_IMAGE"

docker build -t "$FULL_IMAGE" .

if k3d cluster list "$K3D_CLUSTER" >/dev/null 2>&1; then
  k3d image import "$FULL_IMAGE" -c "$K3D_CLUSTER"
else
  echo "warning: no k3d cluster '$K3D_CLUSTER' found; the image was built locally only." >&2
  echo "         The cluster must be able to pull $FULL_IMAGE, or the rollout will time out." >&2
fi

utils/down.sh

# Point the image line at the image built above, whatever name is in the manifest.
render() {
  sed -E -e "s|^( *)image: .*sensordissys-server:.*$|\1image: $FULL_IMAGE|" \
         -e "s|__NODES_PER_RING__|$PER_RING|" "$1"
}

render k8s/connserver.yaml | kubectl apply -f -
kubectl rollout status deployment connserver --timeout=120s

render k8s/statefulset.yaml | kubectl apply -f -
if (( REPLICAS > 0 )); then
  kubectl scale statefulset sensornode --replicas=$REPLICAS
  kubectl rollout status statefulset sensornode --timeout=180s
fi

echo "Swarm is up: $REPLICAS nodes, $PER_RING nodes per ring. Stop it with utils/down.sh"
if [[ "$1" == "dynamic" ]]; then
  echo "Add nodes with utils/add-node.sh [count]"
fi

if [[ "$VIZ" == "--viz" ]]; then
  STERN=$(command -v stern || echo build/tools/stern)
  "$STERN" -l app=sensornode -o raw | python3 utils/convergence.py --live convergence.html
fi
