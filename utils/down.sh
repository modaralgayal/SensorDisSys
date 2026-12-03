#!/usr/bin/env bash
# usage: utils/down.sh [--cluster]
#
# Removes the swarm: the nodes, the connection server and their services.
# With --cluster, deletes the whole k3d cluster instead (K3D_CLUSTER, default: sensornet).
# utils/up.sh creates it again when needed.
set -eo pipefail

if [[ "$1" == "--cluster" ]]; then
  k3d cluster delete "${K3D_CLUSTER:-sensornet}"
  exit 0
fi

kubectl delete statefulset sensornode --ignore-not-found=true --cascade=foreground
kubectl delete deployment connserver --ignore-not-found=true
kubectl delete service sensornode connserver --ignore-not-found=true
