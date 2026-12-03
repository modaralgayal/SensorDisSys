# Deploying SensorDisSys to a Kubernetes cluster

This guide covers building the image, getting it onto the cluster, starting the
nodes, and checking that they are talking to each other.

Run all commands from the repository root.

---

## 0. Prerequisites

- `kubectl` pointing at the target cluster (`kubectl config current-context`)
- `docker` on the machine that builds the image
- `python3` (for the topology generator)
- Optional: `jq`, to filter JSON logs

---

## 1. Choose an image name

The manifests use `sensordissys-server:latest`, which only exists on the machine
that built it. A real cluster pulls images from a **container registry**, so the
image must be pushed to one the cluster can reach (for example Docker Hub, GHCR,
or your university's registry).

The project image is published as `modaralgayal/sensordissys-server` on Docker Hub.
The steps below use that name.

(`k3d image import`, used by `utils/redeploy.sh`, only works for local k3d clusters.)

---

## 2. Build and push the image

```
docker build -t modaralgayal/sensordissys-server:0.2.0 -f Dockerfile.server .
docker push modaralgayal/sensordissys-server:0.2.0
```

Use a fixed version tag, not `latest`, so you know exactly which code is running.

---

## 3. Point the StatefulSet at the image

In `statefulset.yaml`, change the `image:` line under `containers:` to the tag you pushed:

```yaml
          image: modaralgayal/sensordissys-server:0.2.0
```

If the registry is private, the cluster also needs pull credentials. The manifest does not include `imagePullSecrets` yet, so add it under `spec.template.spec` if your cluster requires it.

---

## 4. Create the topology ConfigMap

The StatefulSet reads its peer list from the `swarm-topology` ConfigMap. Create it before the StatefulSet, or the pods will stay in `ContainerCreating`.

Choose the number of rings and nodes per ring. This example uses 1 ring of 3 nodes:

```
python3 utils/generate_topology.py 1 3 > /tmp/topology.txt
kubectl create configmap swarm-topology --from-file=topology.txt=/tmp/topology.txt --dry-run=client -o yaml | kubectl apply -f -
```

Check the file before you deploy:

```
cat /tmp/topology.txt
```

Each line is `<node index> <peer URIs>`. Node 0 has no peers.

---

## 5. Deploy

```
kubectl apply -f statefulset.yaml
kubectl rollout status statefulset sensornode
```

The pods start in order (`sensornode-0`, then `-1`, then `-2`). Each pod becomes Ready only after it is listening on port 5000, so the next pod starts after its peers are up.

The number of replicas must match the number of nodes in the topology. If you change one, change the other.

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

Watch the logs from all nodes:

```
kubectl logs -l app=sensornode --prefix -f --max-log-requests=10
```

What good looks like:

- `listening` on each node.
- `peer connected` with `"direction":"outbound"` on the nodes that have peers.
- `weights updated` lines every few seconds.

What a problem looks like:

- `peer link lost` followed by `reconnecting`, with the delay growing. This means a peer is down or unreachable. The node keeps retrying, so it recovers on its own once the peer is back.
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

This restarts the pods. Set it back to `info` when you are done.

---

## 8. Update to a new version

1. Build and push the new tag (step 2).
2. Change the `image:` line in `statefulset.yaml` (step 3).
3. Apply it:

```
kubectl apply -f statefulset.yaml
kubectl rollout status statefulset sensornode
```

To roll back:

```
kubectl rollout undo statefulset sensornode
```

---

## 9. Scale

The topology must include the new nodes before you scale. Regenerate the ConfigMap (step 4), then:

```
kubectl scale statefulset sensornode --replicas=5
```

If you scale down, the topology still lists the removed nodes as peers of the remaining ones. Regenerate it to match.

---

## 10. Stop and clean up

```
kubectl delete -f statefulset.yaml
kubectl delete configmap swarm-topology
```

The Service `sensornode` is deleted together with the StatefulSet file, because both are in `statefulset.yaml`.

---

## Notes

- `utils/redeploy.sh` builds the image locally and deploys it. It never pushes to a registry. If a k3d cluster named `sensornet` exists, the image is loaded into it. Otherwise it only builds the image, and you must make it available to the cluster yourself (push it to a registry the cluster can reach, then set `IMAGE_NAME` to that name). Overrides: `IMAGE_NAME`, `TAG` (default: git commit, with `-dirty` if the tree has changes), and `K3D_CLUSTER`. Example: `TAG=0.3.0 K3D_CLUSTER=mycluster utils/redeploy.sh 2 2`.
- The topology generator only lets the higher-numbered node dial each link. Check this against the messaging design before relying on the topology's connectivity.
