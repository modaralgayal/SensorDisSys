#!/usr/bin/env bash
# usage: utils/add-node.sh [count]
#
# Adds count nodes (default 1) to a swarm started with utils/up.sh.
# The new nodes join the connection server, which then sends every node its new peers.
set -eo pipefail

COUNT=${1:-1}
CURRENT=$(kubectl get statefulset sensornode -o jsonpath='{.spec.replicas}')

kubectl scale statefulset sensornode --replicas=$(( CURRENT + COUNT ))
kubectl rollout status statefulset sensornode --timeout=180s
echo "Nodes: $(( CURRENT + COUNT ))"
