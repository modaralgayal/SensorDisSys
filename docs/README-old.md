# SensorDisSys (previous README, kept for reference)

Clone this repository, then run it on a Kubernetes cluster as described below.
For more detail, see [docs/DEPLOY.md](DEPLOY.md). The messages the nodes exchange are described in [docs/MESSAGING.md](MESSAGING.md).

## Run on a Kubernetes cluster (k3d)

Install `docker`, [`k3d`](https://k3d.io) and `kubectl` first. `utils/up.sh` creates the local k3d cluster `sensornet` the first time it runs,
and keeps it between runs.

The swarm is the connection server (`k8s/connserver.yaml`) and the nodes (`k8s/statefulset.yaml`), both from the same image.
Every node joins the connection server when it starts, and the server sends all nodes their new peers.

Build the image, load it into the cluster and start a swarm of `<rings> * <nodes per ring>` nodes:
```
utils/up.sh preset <rings> <nodes per ring> [--viz]
```

Or start only the connection server and add the nodes one by one:
```
utils/up.sh dynamic [--viz]
utils/add-node.sh [count]
```
In dynamic mode the ring size comes from `NODES_PER_RING` (default 4). The nodes form a clique until there are enough of them for two rings.

Or run an experiment from a file, with the ring size, the node settings (step size, broadcast interval, starting weights, seed) and a join schedule:
```
utils/up.sh experiments/example.env [--viz]
```
`experiments/example.env` lists every setting with its default. Copy it to set up a new experiment.

`--viz` follows the node logs into the live plot `convergence.html` (see below). Ctrl-C stops the plot and the join schedule, the swarm keeps running.

Stop the swarm, or also delete the k3d cluster when you are done with it:
```
utils/down.sh
utils/down.sh --cluster
```

View logs in real time (one JSON object per line; each line includes the pod name in `--prefix`):
```
kubectl logs -l app=sensornode --prefix -f --max-log-requests=10
kubectl logs deployment/connserver -f
```

Filter to warnings and errors (requires `jq`):
```
kubectl logs -l app=sensornode --prefix | sed 's/^[^{]*//' | jq -c 'select(.level=="warn" or .level=="error")'
```

Change the log level without rebuilding (`debug`, `info`, `warn`, `error`):
```
kubectl set env statefulset/sensornode LOG_LEVEL=debug
```
This restarts the nodes, and restarted nodes are not handled yet (they join again as new nodes). Run `utils/up.sh` again afterwards.

Update after making code changes:
```
utils/up.sh preset <rings> <nodes per ring>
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
{"ts":"2025-05-01T12:04:31.220Z","level":"info","node":"sensornode-2","msg":"peer connected","direction":"outbound","uri":"ws://<pod-ip>:5000","peers":2}
```

- `node`: `NODE_ID` (the pod name, or `connserver` for the connection server).
- `direction`: `inbound` (a peer dialled this node) or `outbound` (this node dialled a peer).
- `level`: controlled by `LOG_LEVEL`, default `info`.
- Outbound links that drop are retried with exponential backoff (1 s up to 30 s). Each retry is logged as `reconnecting`.
