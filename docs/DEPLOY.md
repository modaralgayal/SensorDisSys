# Deploying SensorDisSys to a Kubernetes cluster

This guide covers building the image, getting it onto the cluster, starting the
swarm, and checking that the nodes are talking to each other.

On a local k3d cluster, `utils/up.sh` does steps 1 to 5 for you (see the Notes at the end).
No registry is needed for that.

Run all commands from the repository root.

---

## 0. Prerequisites

- `kubectl` pointing at the target cluster (`kubectl config current-context`)
- `docker` on the machine that builds the image
- For a local cluster: `k3d`. `utils/up.sh` creates the cluster if it doesn't exist yet
- Optional: `jq`, to filter JSON logs

---

## 1. Choose an image name

The manifests use `sensordissys-server:latest`, which only exists on the machine
that built it. That is enough for a local k3d cluster, because `utils/up.sh` loads
the image into the cluster directly.

Any other cluster pulls images from a **container registry**, so the image must be
pushed to one the cluster can reach (for example Docker Hub, GHCR, or your
university's registry). Steps 2 and 3 are only needed in that case. The examples
use `<registry>/sensordissys-server` as the name.

---

## 2. Build and push the image

```
docker build -t <registry>/sensordissys-server:0.3.0 .
docker push <registry>/sensordissys-server:0.3.0
```

Use a fixed version tag, not `latest`, so you know exactly which code is running.
The one image contains both programs: `SensorDisSys` (a node) and `ConnectionServer`.

---

## 3. Point the manifests at the image

`utils/up.sh` does this by itself: run it with `IMAGE_NAME=<registry>/sensordissys-server TAG=0.3.0`.
To deploy by hand instead, change the `image:` line under `containers:` in both
`k8s/connserver.yaml` and `k8s/statefulset.yaml`:

```yaml
          image: <registry>/sensordissys-server:0.3.0
```

If the registry is private, the cluster also needs pull credentials. The manifests do not include `imagePullSecrets` yet, so add it under `spec.template.spec` if your cluster requires it.

---

## 4. Start the connection server

The nodes get their peers from the connection server, so start it first. It takes the
port and the number of nodes per ring. `k8s/connserver.yaml` has a `__NODES_PER_RING__`
placeholder for the second one, which `utils/up.sh` fills in:

```
sed 's/__NODES_PER_RING__/4/' k8s/connserver.yaml | kubectl apply -f -
kubectl rollout status deployment connserver
```

The nodes are connected as a clique until there are enough of them for two rings.
After that, they form rings of this size, each linked to the next. To link the last ring
back to the first as well, set `RING_LOOP=1` on the connection server:
`kubectl set env deployment/connserver RING_LOOP=1` (before adding nodes).

---

## 5. Deploy the nodes

```
kubectl apply -f k8s/statefulset.yaml
kubectl scale statefulset sensornode --replicas=8
kubectl rollout status statefulset sensornode
```

The pods start all at once (`podManagementPolicy: Parallel`). Each node joins the
connection server once it is listening on port 5000. The server handles the joins one
after another, in the order they arrive, so the node ids don't follow the pod numbers.
After every join the server sends all nodes their new peers, and each node closes the
links it no longer needs and dials the new ones.

---

## 6. Verify

Check the pods:

```
kubectl get pods -l app=sensornode -o wide
```

All pods should show `Running` and `1/1` Ready. If a pod is stuck, look at its events:

```
kubectl describe pod sensornode-0
```

Watch the logs from the connection server and all nodes:

```
kubectl logs deployment/connserver -f
kubectl logs -l app=sensornode --prefix -f --max-log-requests=10
```

What good looks like:

- `node joined` and `topology sent` on the connection server, once per node.
- `join sent` and `topology applied` on each node.
- `peer connected` with `"direction":"outbound"` on the nodes that have peers.
- `peer dropped` after a join. This is normal, the topology changed.
- `weights updated` lines every few seconds.

What a problem looks like:

- `peer link lost` followed by `reconnecting`, with the delay growing. This means a peer is down or unreachable. The node keeps retrying, so it recovers on its own once the peer is back.
- `connserver unreachable, retrying` that does not stop. The connection server is not running.
- `invalid message` on a node. This usually means the nodes are running different versions.

To show only warnings and errors (requires `jq`):

```
kubectl logs -l app=sensornode --prefix | sed 's/^[^{]*//' | jq -c 'select(.level=="warn" or .level=="error")'
```

---

## 7. Change the log level

No rebuild is needed:

```
kubectl set env statefulset/sensornode LOG_LEVEL=debug
```

This restarts the pods. Restarted nodes are not handled yet: they join the connection
server again as new nodes. Redeploy with `utils/up.sh` when you are done.

---

## 8. Update to a new version

Run `utils/up.sh` again. It builds the image and replaces the whole swarm.
A rolling update does not work yet, because restarted nodes are not handled.

---

## 9. Scale

Add nodes to a running swarm:

```
utils/add-node.sh 3
```

Scaling down is not supported yet: the connection server keeps removed nodes in the topology.

---

## 10. Stop and clean up

```
utils/down.sh
```

This deletes the nodes, the connection server and their Services. The cluster keeps running.
To delete the local k3d cluster as well:

```
utils/down.sh --cluster
```

---

## Notes

- `utils/up.sh preset <rings> <nodes per ring>` and `utils/up.sh dynamic` build the image locally and deploy the connection server and the nodes. They never push to a registry. If `k3d` is installed, they create the cluster `sensornet` when it does not exist yet and load the image into it. Otherwise they only build the image, and you must make it available to the cluster yourself (push it to a registry the cluster can reach, then set `IMAGE_NAME` to that name). Overrides: `NODES_PER_RING` (dynamic mode, default 4), `IMAGE_NAME`, `TAG` (default: git commit, with `-dirty` if the tree has changes), and `K3D_CLUSTER`. Example: `TAG=0.3.0 K3D_CLUSTER=mycluster utils/up.sh preset 2 4`.
- `utils/up.sh <experiment.env>` reads the ring size, a join schedule and the node settings from a file (see `experiments/example.env`). The node settings are environment variables on the StatefulSet (`STEP_SIZE`, `BROADCAST_MS`, `SEED`, `WEIGHT_COUNT`, `WEIGHT_MEAN`, `WEIGHT_STDDEV`); the nodes use their defaults for the ones that are not set. To change them by hand: `kubectl set env statefulset/sensornode STEP_SIZE=0.1` (this restarts the pods, see step 7).
- `utils/add-node.sh [count]` adds nodes to a running swarm, and `utils/down.sh` removes it. `utils/down.sh --cluster` deletes the k3d cluster too.
- The connection server only lets the higher-numbered node dial each link, so every link is one connection. Messages flow both ways over it.
