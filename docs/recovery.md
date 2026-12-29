# Incident and replacement runbook

[Overview](../README.md) · [Architecture](architecture.md) · [VM installation](deployment.md) · [Operations](operations.md) · [Test design](testing.md)

Start with the last known change, node status, API readiness and an independent client test. Use the `summit_kubectl` and `summit_etcd` shell functions in [operations](operations.md) from a healthy control plane. Collect evidence before changing membership. Keep kubeconfigs, snapshots, keys and token output out of tickets.

![Separate failover sequences for proxy loss and loss of the active etcd leader](failover.svg)

## First five minutes

| Symptom | First evidence | Likely boundary |
| --- | --- | --- |
| VIP times out, direct API works | Address ownership, peer reachability and VRRP logs | Edge failover or routing |
| VIP accepts TCP, HTTPS fails | Direct backend readiness, certificate SAN and HAProxy health checks | API server, backend routing or trust |
| Writes fail across every backend | etcd health, leader, alarms, disk pressure and clock | Quorum or storage |
| Pods remain Pending during maintenance | Scheduling events, resource requests, affinity and PDB status | Capacity or disruption constraints |
| Nodes are NotReady | kubelet, CRI status, Calico Pods and VXLAN reachability | Host or Pod network |
| One control plane is gone | Live membership, member IDs and evidence the old VM cannot return | Member recovery or replacement |

## 1. The API address disappears

On **both** edge hosts, inspect the local address, the tracked process and the service logs.

```bash
ip -br address
sudo systemctl status haproxy keepalived --no-pager
sudo /usr/bin/pgrep -x -r S,R,D haproxy
sudo ss -ltnp 'sport = :8443'
sudo haproxy -c -f /etc/haproxy/haproxy.cfg
sudo keepalived -t -f /etc/keepalived/keepalived.conf
sudo journalctl -u keepalived -u haproxy --since '-10 minutes' --no-pager | tail -60
```

- **Neither edge owns the VIP.** Inspect interface names, priorities, process checks and script permissions. Confirm both hosts use the intended LAN and can send unicast VRRP. A running daemon can remain in FAULT state.
- **Both own it.** Treat this as a split ownership incident. Check IP protocol 112 in both directions, source addresses, router IDs and network partitioning. Isolate the unhealthy edge through your approved network procedure. Verify a single owner from another machine before restoring both peers.
- **Exactly one owner.** Check the client route and ARP behavior. Test the API through the VIP and compare each backend with a trusted kubeconfig.

```bash
read -rp 'Control-plane IP from inventory: ' endpoint
summit_kubectl --server="https://$endpoint:6443" get --raw='/readyz?verbose'
read -rp 'VIP from inventory: ' vip
summit_kubectl --server="https://$vip:8443" get --raw=/readyz
```

A TLS failure warrants checking the endpoint, issuer, SAN and time. Keep certificate verification enabled. An HTTP 403 for the proxy's readiness checks can indicate changed anonymous access policy. Review the health-check identity and design before changing RBAC.

## 2. One control plane stops responding

1. Freeze maintenance and verify the other two control planes. Use `summit_etcd member list -w table`, `summit_etcd endpoint status --cluster -w table` and `summit_etcd alarm list`. A cluster-wide command can return nonzero while one peer is down. Query the two surviving endpoints explicitly to confirm that they agree on a leader.
2. On the affected machine, inspect `systemctl status containerd kubelet`, disk space, time sync, and `sudo crictl --runtime-endpoint unix:///run/containerd/containerd.sock ps -a`. Identify the unhealthy static Pod. Review its logs locally.
3. For a recoverable outage, restore the original node with its original data and identity. Leave membership unchanged. Wait for its applied index to catch up, every endpoint to pass health, and the API server to return Ready.
4. Verify a new write and read through the VIP in a dedicated lab namespace. Confirm exactly one edge owns the address and all nodes have recovered before resuming maintenance.

The following check uses a random name. It assumes the demonstration namespace already exists and removes only the ConfigMap it just created.

```bash
read -rp 'VIP from inventory: ' vip
proof="recovery-$(date +%s)"
summit_kubectl --server="https://$vip:8443" -n summit create configmap "$proof" --from-literal=state=recovered &&
  summit_kubectl --server="https://$vip:8443" -n summit get configmap "$proof" -o jsonpath='{.data.state}' &&
  summit_kubectl --server="https://$vip:8443" -n summit delete configmap "$proof"
```

## 3. Replace a permanently lost control-plane machine

Only use this procedure when two original voting members agree on a leader, the failed host has been fenced from the network and storage, and a fresh verified snapshot is available. Removing the wrong voter can destroy quorum. This decision is intentionally manual.

1. Match the failed host's inventory address with its etcd peer URL and **hexadecimal member ID** in the live membership table. Save the mapping. Check whether the member was already removed. Never remove a healthy member to compensate for a stale Kubernetes Node object.
2. If the failed member is still present, have a second operator verify the mapping and perform `summit_etcd member remove` with that exact ID on a survivor. Verify two healthy voting members. Both are now required. Avoid another disruption.
3. Verify that no workloads or attached volumes remain on the fenced host. Remove the stale Kubernetes Node object using the exact failed name only after checking it. Removing a Node alone does not remove its etcd membership.
4. Prepare a fresh VM with the same inventory hostname and address, unique machine identity and an empty data disk. Verify the replacement SSH host key through an independent console.
5. If the lost host was listed first, reorder the private control inventory to put an **existing healthy control plane first**. Never initialize a new cluster in place of a lost seed. Confirm the new first host has `/etc/kubernetes/admin.conf`, the shared PKI and the correct cluster identity. The playbook renders the init configuration on that host and skips initialization when the admin file exists.
6. Run the [full deployment](deployment.md#5-deploy) against the reconciled inventory. Joined hosts skip enrollment. The replacement obtains fresh credentials and kubeadm performs the etcd join. Do not also add a member by hand.
7. Require three healthy voting members with no learner left behind, one leader, three ready API backends, healthy system Pods and a successful VIP write. Take a new backup.

## 4. Replace a worker

For a planned replacement, [drain the worker](operations.md#3-drain-a-worker-safely) first. For permanent failure, fence it and verify the storage system has detached its volumes before letting another machine use them. Confirm the old Node's identity, remove just that stale Node, replace its VM and verify its host key. Reuse the intended name and address in the inventory. Run the deployment, check the new Node UID and readiness, inspect Pod placement and test the application. Worker replacement requires no etcd voting changes.

## When quorum is lost

With fewer than two of the original three voters available, suspend writes and stop normal cluster maintenance. Prioritize restoration of a second original member with intact storage. Do not remove members, run a fresh `kubeadm init`, or force a new cluster while old members can return.

If a majority cannot be recovered, escalate to a controlled disaster recovery operation.

1. Agree on an authorized restore point and expected data loss. Preserve the old data directories, membership evidence and manifests. Fence all old members and isolate clients before any recovery work.
2. Verify the snapshot digest, revision and restore integrity on isolated infrastructure. Recover matching PKI, encryption keys and control-plane configuration.
3. Follow the [etcd disaster recovery procedure](https://etcd.io/docs/v3.6/op-guide/recovery/) for the installed version. Restore the **same** snapshot into a new directory per member with distinct names and peer URLs, a consistent new cluster token and initial membership. Plan a revision bump and mark old revisions compacted for Kubernetes watchers.
4. Bring up the isolated replacement membership. Verify quorum, alarms and endpoint health before reconnecting API servers. Verify decryption, object inventory, controllers, storage consistency and application data before returning traffic.
5. Record the actual recovery time and recovered revision, reconcile changes after the snapshot and rotate exposed credentials. The CI restore drill establishes snapshot readability. A full multi-host disaster recovery exercise is a separate acceptance requirement.

## If setup stalls

| Failure | Check | Next action |
| --- | --- | --- |
| Calico or tool checksum mismatch | Inspect version, official release and download path | Stop and review a version and checksum update together |
| Package not found | Check the minor channel and `apt-cache madison kubeadm` | Align package pins on all machines |
| `kubeadm join` interrupted | Inspect the Node, kubelet configuration and etcd membership before retrying | Remove abandoned credentials on reachable hosts. Determine whether enrollment already completed |
| Calico unready | Inspect `kubectl -n kube-system describe ds calico-node`, agent logs, container image access and tunnel MTU | Fix the specific network or registry issue and wait for all agents |
| Drain blocked | Inspect PDB allowance, events and remaining capacity | Restore healthy replicas or add capacity before retrying |
| CI was cancelled | Check the named Docker resources from the run log | Follow [interrupted-run cleanup](testing.md#cleanup) on a local test machine |
