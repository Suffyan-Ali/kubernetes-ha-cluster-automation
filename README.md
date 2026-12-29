# Highly Available Kubernetes Cluster from Scratch

[![HA verification](https://github.com/Suffyan-Ali/kubernetes-ha-cluster-automation/actions/workflows/verify.yml/badge.svg?branch=main)](https://github.com/Suffyan-Ali/kubernetes-ha-cluster-automation/actions/workflows/verify.yml)

**Project 06 of 10 · Suffyan Ali · Kubernetes engineering portfolio**

**Can Kubernetes still commit a new write when the control-plane node hosting the etcd leader stops responding?**

This project builds a three-member Kubernetes control plane with kubeadm and Ansible. Its failure drills stop the active API proxy, pause the actual etcd leader's machine and drain an occupied worker, one event at a time. After each change the tests look for evidence that service has recovered.

[Architecture](docs/architecture.md) · [Run the tests](docs/testing.md) · [Deploy on Ubuntu](docs/deployment.md) · [Operations](docs/operations.md) · [Incident recovery](docs/recovery.md)

![Architecture of the six-node Kubernetes cluster and its two redundant API balancers](docs/topology.svg)

## Review the project in three minutes

1. Open the [Actions results](https://github.com/Suffyan-Ali/kubernetes-ha-cluster-automation/actions/workflows/verify.yml) and select a completed run. The summary records which checks passed on that commit.
2. Read [the two failover sequences](docs/architecture.md#what-actually-fails-over). VRRP moves the API address between proxies. Raft elects a database leader among the surviving voters.
3. Inspect [the test harness](lab.py). The verifier uses a fresh value for each API write and reads it through the floating address. The control-plane test checks that the failed node is still paused when the write succeeds.
4. Review [the incident runbook](docs/recovery.md) to see when to wait for an old member, replace a fenced machine or start disaster recovery.

## Two ways to run it

| | Disposable verification lab | Dedicated virtual machines |
| --- | --- | --- |
| Environment | One Linux Docker host with kind | Eight Ubuntu 24.04 VMs and a controller |
| Topology | Three control planes, three workers and two test proxies | Three control planes, at least three workers and two edge hosts |
| Bootstrap | kind with Kubernetes 1.35.8 | Ansible and kubeadm 1.35.12 |
| Networking | Calico VXLAN and the shared HAProxy and Keepalived templates | Calico VXLAN, unicast VRRP and a reserved LAN address |
| Evidence | Automated failure injection, snapshots, HTTP response and cleanup | Operator validation of SSH, packages, systemd, the physical LAN and host placement |
| Start | [Linux test guide](docs/testing.md) | [Step-by-step VM deployment](docs/deployment.md) |

### Quick start on Ubuntu

Use a dedicated Linux x86-64 machine with Python 3.12, venv, Git, curl and a local [Docker Engine](https://docs.docker.com/engine/install/ubuntu/). Check [resource and network prerequisites](docs/testing.md#1-prepare-a-test-controller) first. No cloud credentials or existing cluster are required.

```bash
git clone https://github.com/Suffyan-Ali/kubernetes-ha-cluster-automation.git
cd kubernetes-ha-cluster-automation
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
bash tools.sh
bash check.sh
python3 -u lab.py
cat .lab/results.md
```

The first check runs locally without Docker, including a real three-process etcd election and a restored data read. The live lab uses its own kubeconfig and removes its cluster after testing. The VM playbook is separate and requires an explicit deployment command.

## Engineering decisions

| Component | Implementation | Why it matters |
| --- | --- | --- |
| Host provisioning | [Ansible playbook](cluster.yml) and [Linux configuration](node.yml) | Configure containerd, kernel networking, systemd cgroups and package holds before enrollment |
| Node identity | [Init](templates/init.yml.j2) and [join templates](templates/join.yml.j2) | Pin the API endpoint and CA hash. Only joining control planes get the certificate key |
| Front end | [HAProxy](templates/haproxy.cfg.j2) and [Keepalived](templates/keepalived.conf.j2) | Check API readiness separately from virtual address ownership |
| Network | [Inventory validation and Calico rendering](prepare.py) | Reject duplicate addresses and overlapping CIDRs before installation |
| State recovery | [etcd exercise](quorum.py) | Verify leader replacement, catch-up and a known value read after restore |
| Workload disruption | [Three-replica HTTP service](workload.yml) | Require two available replicas during voluntary eviction and verify replacement |
| Verification | [Design tests](test_design.py) and [GitHub Actions](.github/workflows/verify.yml) | Exercise the same repository tests on a fresh runner with read-only repository permissions |

## Scope of the evidence

Hosted CI exercises real Kubernetes, Calico, HAProxy, Keepalived and etcd on **one Docker host**. It validates VM configuration files offline. Physical failure domains, an eight-VM installation, production upgrades and full disaster recovery require a separate environment. The tests allow clients to reconnect and make no zero-downtime claim.

For ongoing maintenance, see [etcd backups](docs/operations.md#2-check-etcd-and-back-up-cluster-state), [certificate renewal](docs/operations.md#4-review-and-renew-certificates), [rolling upgrades](docs/operations.md#5-upgrade-kubernetes) and [node replacement](docs/recovery.md#3-replace-a-permanently-lost-control-plane-machine).

## Portfolio

[01 · EKS infrastructure](https://github.com/Suffyan-Ali/aws-eks-terraform-platform) · [02 · CI/CD and GitOps](https://github.com/Suffyan-Ali/kubernetes-gitops-cicd) · [03 · Troubleshooting](https://github.com/Suffyan-Ali/kubernetes-troubleshooting-labs) · [04 · Observability](https://github.com/Suffyan-Ali/kubernetes-observability-stack) · [05 · Security](https://github.com/Suffyan-Ali/kubernetes-security-devsecops) · [Suffyan Ali](https://github.com/Suffyan-Ali)
