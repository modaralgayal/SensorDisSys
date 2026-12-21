#!/usr/bin/env bash
# usage: utils/up.sh preset <rings> <nodes per ring> [--viz]
#        utils/up.sh dynamic [--viz]
#        utils/up.sh <experiment.env> [--viz]
#
# Builds the server image locally and starts the swarm with it. Nothing is pushed to a registry.
#   preset          starts the connection server and rings * nodes per ring nodes, all at once
#   dynamic         starts only the connection server, add nodes with utils/add-node.sh
#   experiment.env  ring size, node settings and a join schedule from a file,
#                   see experiments/example.env
#   --viz           afterwards, follows the node logs into the live plot convergence.html
#                   (Ctrl-C stops the plot and the join schedule, the swarm keeps running)
# Whatever was deployed before is removed first (utils/down.sh).
#
# If k3d is installed, the k3d cluster is created when it doesn't exist yet, and the image
# is loaded into it directly. For other clusters, the image is only built on this machine.
# Make it available to the cluster yourself (push to a registry it can reach and set
# IMAGE_NAME to that name).
#
# Environment overrides:
#   NODES_PER_RING  ring size in dynamic mode   (default: 4)
#   RING_LOOP       1 links the last ring back to the first (default: a chain of rings)
#   STEP_SIZE, BROADCAST_MS, SEED, WEIGHT_COUNT, WEIGHT_MEAN, WEIGHT_STDDEV
#                   node settings, see experiments/example.env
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
  *.env)
    source "$1"
    PER_RING=${NODES_PER_RING:-4}
    REPLICAS=${START_NODES:-0}
    VIZ=$2
    ;;
  *)
    echo "usage: utils/up.sh preset <rings> <nodes per ring> [--viz] | dynamic [--viz] | <experiment.env> [--viz]" >&2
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
if [[ -n "$RING_LOOP" ]]; then
  kubectl set env deployment/connserver RING_LOOP="$RING_LOOP"
fi
kubectl rollout status deployment connserver --timeout=120s

render k8s/statefulset.yaml | kubectl apply -f -

# Node settings, from the experiment file or the environment. Unset ones keep the defaults in the code.
SETTINGS=()
for key in STEP_SIZE BROADCAST_MS SEED WEIGHT_COUNT WEIGHT_MEAN WEIGHT_STDDEV; do
  if [[ -n "${!key}" ]]; then
    SETTINGS+=("$key=${!key}")
  fi
done
if (( ${#SETTINGS[@]} > 0 )); then
  kubectl set env statefulset/sensornode "${SETTINGS[@]}"
fi

if (( REPLICAS > 0 )); then
  kubectl scale statefulset sensornode --replicas=$REPLICAS
  kubectl rollout status statefulset sensornode --timeout=180s
fi

echo "Swarm is up: $REPLICAS nodes, $PER_RING nodes per ring. Stop it with utils/down.sh"
if [[ "$1" == "dynamic" ]]; then
  echo "Add nodes with utils/add-node.sh [count]"
fi

# Join schedule: every JOIN_EVERY seconds, JOIN_BATCH more nodes, until there are TOTAL_NODES.
join_schedule() {
  local nodes=$REPLICAS
  while (( nodes < TOTAL_NODES )); do
    sleep "$JOIN_EVERY"
    nodes=$(( nodes + JOIN_BATCH < TOTAL_NODES ? nodes + JOIN_BATCH : TOTAL_NODES ))
    kubectl scale statefulset sensornode --replicas=$nodes >/dev/null
    echo "Join schedule: $nodes nodes"
  done
}

if [[ "$VIZ" == "--viz" ]]; then
  if [[ -n "$TOTAL_NODES" ]]; then
    join_schedule &
    trap "kill $! 2>/dev/null" EXIT
  fi
  STERN=$(command -v stern || echo build/tools/stern)
  "$STERN" -l 'app in (sensornode, connserver)' -o raw | python3 utils/convergence.py --live convergence.html
elif [[ -n "$TOTAL_NODES" ]]; then
  join_schedule
fi
