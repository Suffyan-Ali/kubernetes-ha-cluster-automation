# Architecture and failure boundaries

[Overview](../README.md) · [VM installation](deployment.md) · [Test design](testing.md) · [Operations](operations.md) · [Recovery](recovery.md)

## One endpoint, two separate elections

The design keeps the Kubernetes API at a single address while the machines behind that address can change. Keepalived elects an owner for the virtual IP (VIP). Separately, the three etcd members use Raft to elect the leader responsible for committing changes. Losing a proxy does not require a database election.

![A Kubernetes API VIP sits on the active HAProxy host. Each of three control-plane nodes hosts one etcd member. Three workers share a Calico overlay.](topology.svg)

The addresses below are examples for an isolated IPv4 LAN. The VM inventory uses a reserved documentation subnet. Replace it before deployment.

| Machines | Example addresses | Responsibilities |
| --- | --- | --- |
| `edge1` and `edge2` | 192.0.2.11 and .12 | HAProxy runs on both hosts. Keepalived advertises .10 on one interface |
| `cp1`, `cp2`, `cp3` | 192.0.2.21–23 | API server, controller manager, scheduler and one local etcd member per node |
| `worker1`, `worker2`, `worker3` | 192.0.2.31–33 | kubelet, containerd, workload Pods and the node networking agents |

For independent failure domains, put each control-plane VM on a different physical host with independent storage. Separate the balancers too. Eight guests on a laptop can demonstrate software behavior but share a physical point of failure.

## Follow a write

1. A client opens a TLS connection to the configured `controlPlaneEndpoint` at `VIP:8443`. HAProxy forwards the byte stream to a healthy API server on 6443. The client checks the server certificate. The VIP is included in the VM certificate's subject alternative names.
2. The API server authenticates the caller, checks authorization and applies admission controls. An accepted object change travels over a protected etcd client connection.
3. The local etcd member participates in a three-voter cluster. The leader replicates the change and can commit once a majority acknowledges it. A successful response for a newly created value demonstrates that a write completed.
4. Controllers observe changes and reconcile desired state. For a Deployment, the Deployment controller creates or updates a ReplicaSet, which creates Pods. The scheduler assigns each unscheduled Pod. The kubelet asks containerd to start it and reports readiness.
5. The Calico node agent provides Pod networking through the VXLAN overlay. kube-proxy supplies Service routing. Application traffic does not normally traverse the control-plane VIP.

The example workload exposes a ClusterIP Service. The test sends a request through the Kubernetes Service proxy to verify a real backend responds. This covers API-to-Service reachability. It does not test an Internet-facing application ingress.

## What actually fails over

![Parallel explanations of the two experiments. VRRP moves a virtual address after a proxy stops. A surviving pair of database members elects a new leader after a different failure.](failover.svg)

**API edge.** Both [Keepalived configurations](../templates/keepalived.conf.j2) start in BACKUP state. Unicast advertisements, priority 150 versus 100 and process tracking elect the preferred host. The unweighted check enters a fault state when HAProxy disappears. The higher-priority host can reclaim the address after it recovers. A surviving VIP cannot preserve an existing TCP session. Clients need reconnect and retry behavior.

**Backend health.** [HAProxy](../templates/haproxy.cfg.j2) probes `/readyz` over HTTPS, expects HTTP 200 and removes failed backends after two failed checks. A TCP listener alone could exist on an unready server. The anonymous health check assumes the standard kubeadm readiness permissions. Its `verify none` applies only to these synthetic checks. In a production deployment, provision a trusted health-check CA and verify backend identities. Client traffic remains TLS passthrough.

**Failure boundary.** Process tracking cannot detect every hung process or a broken route between an otherwise healthy proxy and the API. Both proxies might also claim the address during a VRRP partition. Monitor the VIP externally, verify peer communication and add a tested path-aware health check before relying on it in production.

**Stacked etcd.** A lost control-plane machine removes an API backend and an etcd voter together. This saves three dedicated hosts at the cost of coupling those failures. Quorum is `floor(N / 2) + 1`.

| Voters configured | Votes required | Voters lost without losing quorum |
| ---: | ---: | ---: |
| 2 | 2 | 0 |
| 3 | 2 | 1 |
| 4 | 3 | 1 |
| 5 | 3 | 2 |

If two of the three hosts are unavailable, an application may continue serving existing traffic while Kubernetes cannot commit changes. Stop voluntary disruptions and follow [quorum recovery](recovery.md#when-quorum-is-lost).

## How nodes join

```mermaid
sequenceDiagram
    participant A as Ansible
    participant S as First control plane
    participant N as Joining node
    participant V as API VIP
    A->>S: Create short-lived token and CA pin
    opt Additional control plane only
        A->>S: Encrypt and upload shared certificates
        S-->>A: Temporary certificate key
    end
    A->>N: Install root-only join configuration
    N->>V: Validate cluster identity and bootstrap
    V-->>N: Complete enrollment
    A->>N: Remove transient configuration
    A->>S: Revoke the token
    A->>S: Wait for node readiness
```

[cluster.yml](../cluster.yml) initializes the first listed control plane. It waits for each new host before proceeding. The join configuration pins the CA public key. Only an additional control plane receives the certificate decryption key. The join file lives under `/run` with mode 0600. Ansible suppresses the credential-bearing output and runs cleanup on ordinary failures. An unreachable machine or interrupted controller can still require manual cleanup.

## Implementation decisions

| Decision | Reason | Trade-off |
| --- | --- | --- |
| Kubernetes v1.35.12 on VMs | Pin kubeadm, kubelet and kubectl to the same patch | The kind test uses the separately published v1.35.8 node image |
| Generated containerd configuration | Start from the installed runtime's defaults and select systemd cgroups | Requires clean hosts and a recognized runc setting |
| Calico VXLAN | Avoid BGP peering in a small private network | Requires UDP 4789 and adequate MTU along every node path |
| Local Ansible rendering | Validate all join files before contacting VMs | Cannot validate the physical LAN or Ubuntu services |
| Three echo replicas and a PDB | Exercise voluntary eviction while keeping two replicas available | Spare CPU, memory and scheduling capacity are still necessary |

## Primary references

- [kubeadm HA topologies](https://kubernetes.io/docs/setup/production-environment/tools/kubeadm/ha-topology/) and [HA installation](https://kubernetes.io/docs/setup/production-environment/tools/kubeadm/high-availability/)
- [kubeadm v1beta4](https://kubernetes.io/docs/reference/config-api/kubeadm-config.v1beta4/) and [container runtime configuration](https://kubernetes.io/docs/setup/production-environment/container-runtimes/)
- [Calico requirements](https://docs.tigera.io/calico/latest/getting-started/kubernetes/requirements), [HAProxy configuration](https://docs.haproxy.org/2.8/configuration.html) and [Keepalived configuration](https://www.keepalived.org/manpage.html)
- [etcd runtime membership](https://etcd.io/docs/v3.6/op-guide/runtime-configuration/) and [disaster recovery](https://etcd.io/docs/v3.6/op-guide/recovery/)
