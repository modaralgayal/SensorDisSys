# SensorDisSys

A work in progress distributed system for federated learning that currently provides a set of nodes in a cluster with a connection server that average weights to learn from each other.

## What you need

- `docker`
- [`k3d`](https://k3d.io) and `kubectl`. k3d runs a small Kubernetes cluster inside docker.
- `python3` and `stern`, only for the live plot. If you don't have stern, cmake can fetch it:
  ```
  cmake -B build && cmake --build build --target stern
  ```

## Running it

Everything goes through the scripts in `utils/`.
The first run creates the k3d cluster `sensornet`, after that it's reused.
Every run builds the image again, so this is also how you deploy code changes.

A fixed swarm, e.g. 3 rings of 4 nodes:
```
utils/up.sh preset 3 4 --viz
```

Only the connection server, and you add the nodes yourself (from another terminal):
```
utils/up.sh dynamic --viz
utils/add-node.sh 4
```

An experiment from a file:
```
utils/up.sh experiments/example.env --viz
```
The file sets the ring size, a join schedule and the node settings (step size, broadcast interval, starting weights, seed).
Copy it to make your own. Anything you leave out gets the default.

`--viz` is optional. It follows the logs into `convergence.html`. Open it in a browser, it reloads by itself.
Ctrl-C stops the plot (and the join schedule), the swarm keeps running.

Stop it:
```
utils/down.sh             # removes the swarm
utils/down.sh --cluster   # removes the k3d cluster too
```

## Good to know

- The swarm is a clique until there are enough nodes for two rings. After that it's rings of the set size, each linked to the next.
  With `RING_LOOP=1` the last ring is linked back to the first as well.
- Stay under ~100 nodes. A single k3d node fits 110 pods, and we've had the cluster get stuck around there.
  If kubectl stops answering, `k3d cluster stop sensornet && k3d cluster start sensornet` fixed it.
- Restarted or removed nodes aren't handled yet, so only scale up, and redeploy with `up.sh` otherwise.
- Logs: `kubectl logs deployment/connserver -f` for the server, `stern -l app=sensornode` for the nodes.

## More

- [docs/DEPLOY.md](docs/DEPLOY.md): deploying step by step, other clusters, what the logs should look like
- [docs/MESSAGING.md](docs/MESSAGING.md): the messages between the nodes
- [docs/README-old.md](docs/README-old.md): the previous README, with more on logging and the log format
