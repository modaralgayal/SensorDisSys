# SensorDisSys

Clone this repository, then choose how to run it.

## Run locally with Docker Compose

Starts two nodes (`server` on port 5000, `client` on port 5001 dialling the server):

```
docker compose up --build
```

## Run on a Kubernetes cluster (k3d)

Create the cluster:
```
k3d cluster create sensornet

kubectl get nodes
```

Build the image and import it into the cluster:
```
docker build -t sensordissys-server:latest -f Dockerfile.server .

k3d image import sensordissys-server:latest -c sensornet
```

Create the topology ConfigMap. The StatefulSet reads its peer list from it, so this must exist before the pods start. `utils/redeploy.sh` does this step for you (see below).
```
python3 utils/generate_topology.py 1 3 > /tmp/topology.txt

kubectl create configmap swarm-topology --from-file=topology.txt=/tmp/topology.txt \
  --dry-run=client -o yaml | kubectl apply -f -
```
The arguments are `<rings> <nodes per ring>`. The example gives 3 nodes.

Deploy:
```
kubectl apply -f statefulset.yaml

kubectl get pods -l app=sensornode -w
```

Or do the whole build, import, topology, deploy and log-tail cycle in one step:
```
utils/redeploy.sh <rings> <nodes per ring> [--no-logs]
```

View logs in real time (one JSON object per line; each line includes the pod name in `--prefix`):
```
kubectl logs -l app=sensornode --prefix -f --max-log-requests=10
```

Filter to warnings and errors (requires `jq`):
```
kubectl logs -l app=sensornode --prefix | sed 's/^[^{]*//' | jq -c 'select(.level=="warn" or .level=="error")'
```

Change the log level without rebuilding (`debug`, `info`, `warn`, `error`):
```
kubectl set env statefulset/sensornode LOG_LEVEL=debug
```

Scale (optional; the topology ConfigMap must include the new nodes):
```
kubectl scale statefulset sensornode --replicas=5
```

Update after making code changes:
```
utils/redeploy.sh <rings> <nodes per ring>
```

## Logging

### Live view with stern

[stern](https://github.com/stern/stern) tails every sensornode pod at once, colors each pod differently, and keeps following pods that restart. Install it from the releases page or with `brew install stern`.

```
stern -l app=sensornode              # all nodes, pod name prefix on each line
stern -l app=sensornode -o raw       # message only, for piping into jq
stern -l app=sensornode --since 10m  # start from the last 10 minutes
```

Show only warnings and errors:
```
stern -l app=sensornode -o raw | jq -c 'select(.level=="warn" or .level=="error")'
```
Run the pyplot: 
```
stern -l app=sensornode -o raw | python3 utils/convergence.py --live convergence.html
```

### Log format

Every log line is one compact JSON object on stderr:

```
{"ts":"2025-05-01T12:04:31.220Z","level":"info","node":"sensornode-2","msg":"peer connected","direction":"outbound","uri":"ws://sensornode-0.sensornode:5000","peers":2}
```

- `node`: `NODE_ID` (the pod name in Kubernetes, `server`/`client` in Compose).
- `direction`: `inbound` (a peer dialled this node) or `outbound` (this node dialled a peer).
- `level`: controlled by `LOG_LEVEL`, default `info`.
- Outbound links that drop are retried with exponential backoff (1 s up to 30 s). Each retry is logged as `reconnecting`.
