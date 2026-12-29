# Operate the cluster

[Overview](../README.md) · [Deployment](deployment.md) · [Failure recovery](recovery.md) · [Test evidence](testing.md)

The following procedures target the **dedicated VM deployment**. Use a maintenance window. Work on one machine at a time. Keep two healthy control planes and a working API path throughout. Stop if a health check fails. Every command assumes the intended inventory, host and cluster have already been verified.

## 1. Establish a baseline

On a healthy control plane, use a Bash session. The following function keeps the cluster selection explicit.

```bash
summit_kubectl() {
  sudo kubectl --kubeconfig=/etc/kubernetes/admin.conf "$@"
}
summit_kubectl config current-context
summit_kubectl get nodes -o wide
summit_kubectl get --raw='/readyz?verbose'
summit_kubectl -n kube-system get pods -o wide
summit_kubectl get pdb -A
summit_kubectl get events -A --sort-by=.metadata.creationTimestamp | tail -20
```

Confirm the expected six or more nodes, Ready API servers, three etcd Pods and no active storage or network incident. Compare the node addresses with the inventory. Verify the VIP from a separate client. For each balancer, inspect `ip -br address` and `systemctl is-active haproxy keepalived`. Only one host should own the VIP.

## 2. Check etcd and back up cluster state

Use the tool release appropriate for the running etcd server. The project pins 3.6.6 for the reference configuration. Inspect the image in `/etc/kubernetes/manifests/etcd.yaml` before choosing the client. To install just the two verified command-line binaries on a control plane, run the following from a trusted checkout there.

```bash
sudo grep 'image:' /etc/kubernetes/manifests/etcd.yaml
bash tools.sh
sudo install -m 0755 .lab/bin/etcdctl .lab/bin/etcdutl /usr/local/bin/
```

Keep etcd client certificates on the control plane. In the same shell, define the wrapper and verify every member.

```bash
summit_etcd() {
  sudo /usr/local/bin/etcdctl --endpoints=https://127.0.0.1:2379 \
    --cacert=/etc/kubernetes/pki/etcd/ca.crt \
    --cert=/etc/kubernetes/pki/etcd/healthcheck-client.crt \
    --key=/etc/kubernetes/pki/etcd/healthcheck-client.key "$@"
}
summit_etcd member list -w table
summit_etcd endpoint status --cluster -w table
summit_etcd endpoint health --cluster
summit_etcd alarm list
```

Expect three distinct voter IDs, exactly one leader, three healthy endpoints and no alarms. A persistent gap in applied indexes deserves investigation before proceeding.

Save from one healthy endpoint to a new, restricted destination.

```bash
sudo install -d -m 0700 /var/backups/summit
backup="/var/backups/summit/etcd-$(date -u +%Y%m%dT%H%M%SZ).db"
summit_etcd snapshot save "$backup"
sudo chmod 0600 "$backup"
sudo /usr/local/bin/etcdutl snapshot status "$backup" -w table
sudo sha256sum "$backup"
```

Record the revision, key count, digest, host and UTC time. Encrypt the snapshot and transfer it to restricted off-host storage under your organization's retention policy. Back up cluster PKI, service-account keys, encryption configuration and external secrets through separate controlled procedures. An etcd snapshot can contain Secrets and does not include persistent volume contents.

Test integrity in an unused directory with enough free space. This creates a separate offline data directory. Never point a running member at this test path.

```bash
checkdir=$(sudo mktemp -d /var/backups/summit/check.XXXXXXXX)
sudo /usr/local/bin/etcdutl snapshot restore "$backup" --data-dir "$checkdir/restored"
sudo test -s "$checkdir/restored/member/snap/db"
```

Treat restored data as sensitive. Dispose of the isolated copy according to your backup policy. The [automated standalone test](../quorum.py) also starts an isolated restored member and verifies a known value.

## 3. Drain a worker safely

Use `summit_kubectl` from the first section. Inspect the specific node before cordoning. Check free capacity, topology constraints, storage attachment, PDBs, local storage and unmanaged Pods.

```bash
worker=worker1
summit_kubectl get pods -A --field-selector "spec.nodeName=$worker" -o wide
summit_kubectl get pdb -A
summit_kubectl cordon "$worker"
summit_kubectl drain "$worker" --ignore-daemonsets --timeout=10m
```

If eviction blocks, identify the affected Pod and inspect its controller and budget. Restore healthy replicas or add capacity first. Avoid forcing deletion or bypassing the eviction API. The disposable lab permits removal of temporary emptyDir data. On a real node, an operator must assess possible data loss first.

Perform the planned repair, reboot or runtime update. Confirm the kubelet and containerd are healthy, then return the node to service.

```bash
summit_kubectl wait --for=condition=Ready "node/$worker" --timeout=5m
summit_kubectl uncordon "$worker"
summit_kubectl get nodes
summit_kubectl -n summit get pods,pdb -o wide
```

Uncordoning permits future scheduling. Existing healthy Pods may remain on the other workers.

## 4. Review and renew certificates

On **every** control plane, collect the expiry report.

```bash
sudo kubeadm certs check-expiration
sudo openssl x509 -in /etc/kubernetes/pki/apiserver.crt -noout -dates -ext subjectAltName
```

For kubeadm-managed leaf certificates, schedule renewal before expiry. Back up PKI and etcd, confirm the other two control planes are healthy and follow the [certificate maintenance guide](https://kubernetes.io/docs/tasks/administer-cluster/kubeadm/kubeadm-certs/). A separate process is required for external CAs or CA rotation.

1. Choose **one** control-plane host. Monitor API health through the VIP from another machine.
2. Run `sudo kubeadm certs renew all` on that host only. This renews locally managed certificates using the existing attributes.
3. Restart affected static Pods individually. Move one manifest to a secured directory **outside** `/etc/kubernetes/manifests`, wait for kubelet to stop that Pod and return the same manifest. Confirm the new container is running before handling the next one. For etcd, first confirm that the other two members are healthy and verify quorum again immediately after it returns.
4. Check `sudo crictl --runtime-endpoint unix:///run/containerd/containerd.sock ps`, the readiness endpoint, member health and the expiry report. Inspect the serving certificate as well as the file on disk.
5. Refresh any authorized copies of renewed kubeconfigs through secure channels. Finish this host and repeat sequentially. Kubelet client rotation is configured separately. Review pending CSRs against known node identities.

## 5. Upgrade Kubernetes

The installer pins one release and rejects unexpected kubeadm versions. Upgrades are supervised operations. Choose a supported target, inspect its release notes and [kubeadm upgrade instructions](https://kubernetes.io/docs/tasks/administer-cluster/kubeadm/kubeadm-upgrade/), confirm the CNI and runtime compatibility matrix and test on a disposable copy. Never skip a minor version.

The example shows a **patch upgrade within the configured 1.35 channel**. Select only a version available for all three packages and newer than the current deployment. For a minor upgrade, update the signed package channel, key verification, validation rules and all version pins in a reviewed branch first.

```bash
sudo apt-get update
apt-cache madison kubeadm
apt-cache madison kubelet
apt-cache madison kubectl
read -rp 'Reviewed patch target, without v: ' target
```

On the **first control plane**, after a verified backup and health review, install kubeadm, inspect the plan and proceed only if it is acceptable.

```bash
sudo apt-get install -y --allow-change-held-packages "kubeadm=$target-1.1"
sudo apt-mark hold kubeadm
sudo kubeadm upgrade plan
```

```bash
sudo kubeadm upgrade apply "v$target"
```

For each **additional control plane**, then each **worker**, install that same kubeadm version and use `sudo kubeadm upgrade node` in place of `upgrade apply`. Complete one node before moving on. Follow the selected release's guidance for Calico upgrades.

For every machine, drain it from a healthy admin endpoint before updating its kubelet. On the drained machine, with the reviewed target variable set, run the following.

```bash
sudo apt-get install -y --allow-change-held-packages "kubelet=$target-1.1" "kubectl=$target-1.1"
sudo apt-mark hold kubelet kubectl
sudo systemctl daemon-reload
sudo systemctl restart kubelet
sudo systemctl is-active containerd kubelet
```

Verify readiness, version, etcd status, Calico, DNS and the demo service. Uncordon and record the result. Update the inventory patch only after all machines have converged. If an upgrade fails, pause the rollout, preserve logs and follow the release-specific recovery procedure. Restoring etcd alone does not roll back binaries, manifests or PKI.
