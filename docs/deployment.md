# Deploy on eight Ubuntu virtual machines

[Overview](../README.md) · [Architecture](architecture.md) · [Disposable test](testing.md) · [Operations](operations.md) · [Recovery](recovery.md)

This path starts with **existing, dedicated Ubuntu 24.04 AMD64 servers**. It configures the hosts over SSH. It does not create VMs, allocate cloud addresses or open firewalls. For the single-machine demonstration use the [test guide](testing.md).

## 1. Plan the hosts

Use a separate Linux controller with Python 3.12, Git, SSH and a trusted checkout. These are suggested starting sizes for a small lab. Budget additional resources for application workloads.

| Inventory group | Count | Suggested per machine | Hostnames |
| --- | ---: | --- | --- |
| `balancers` | 2 | 1 vCPU, 1 GiB RAM, 10 GiB disk | `edge1` and `edge2` |
| `control` | 3 | 2 vCPU, 4 GiB RAM, 30 GiB low-latency SSD | `cp1` through `cp3` |
| `workers` | 3 or more | 2 vCPU, 4 GiB RAM, 30 GiB disk | `worker1` through `worker3` initially |

Set unique persistent hostnames, MAC addresses, machine IDs and private addresses. Ensure the VMs can resolve one another by hostname and have synchronized clocks. Disable swap persistently on the six Kubernetes machines before installation. Check with `swapon --show` after reboot. Use a dedicated account with trusted SSH keys and sudo access. Verify host key fingerprints through your VM console before accepting them.

Use a shared layer-2 segment where both balancers can advertise one reserved unused IPv4 address. Exclude the VIP from DHCP. Ensure the hypervisor allows secondary addresses and gratuitous ARP. On networks that block floating addresses use a supported load balancer design before proceeding.

### Network access

Restrict these paths to the listed peers. Include return traffic. Verify outbound DNS, time synchronization, HTTPS package repositories and image registries. Use an appropriate VXLAN MTU for your underlay.

| Source | Destination | Protocol |
| --- | --- | --- |
| Ansible controller | Eight VMs | TCP 22 |
| API clients and nodes | VIP | TCP 8443 |
| Both balancers and authorized internal clients | API servers | TCP 6443 |
| Balancer peers | Each other | IP protocol 112 for unicast VRRP |
| Control-plane nodes | etcd on the control planes | TCP 2379 for clients and 2380 for peers |
| API servers | All kubelets | TCP 10250 |
| Kubernetes node addresses | Each other | UDP 4789 for VXLAN |

Check the [Kubernetes port reference](https://kubernetes.io/docs/reference/networking/ports-and-protocols/) for additions specific to your environment. Keep etcd private. No public NodePort or SSH exposure is required by this example.

## 2. Prepare the controller

```bash
sudo apt-get update
sudo apt-get install -y git python3-venv curl openssh-client ca-certificates
git clone https://github.com/Suffyan-Ali/kubernetes-ha-cluster-automation.git
cd kubernetes-ha-cluster-automation
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
bash tools.sh
bash check.sh
```

The checks exercise the supplied documentation inventory locally. Six `ok` responses from kubeadm indicate that the rendered files parsed. No SSH session to a sample IP is needed.

## 3. Create a private inventory

```bash
umask 077
cp inventory.yml private.yml
${EDITOR:-nano} private.yml
python3 prepare.py private.yml --check-only
ansible-inventory -i private.yml --graph
```

- Replace every `192.0.2.x` address and `lan` with your subnet and the actual addresses. Keep the same inventory structure. The validator reads a single static YAML file.
- Set the balancer `interface` fields using `ip -br address` on each VM. Use a VRRP ID unique on your segment. Priorities must differ.
- Match each inventory name to the short hostname. Retain the intended first controller at the top of `control.hosts`. It initializes the cluster and issues join credentials.
- Choose Pod and Service ranges that do not overlap the LAN, other routed networks or VPNs. The validator checks the three declared networks. It cannot inspect distant routes.
- Set `ansible_user` to your SSH user. Keep keys in your SSH agent. The ignored `private.yml` should contain no passwords.

## 4. Check access and inspect rendered configurations

```bash
ansible -i private.yml all -m ansible.builtin.ping
ansible -i private.yml all -b -m ansible.builtin.command -a 'id -u'
ansible -i private.yml 'control:workers' -m ansible.builtin.command -a 'swapon --show'
ansible -i private.yml balancers -m ansible.builtin.command -a 'ip -br address'
ansible-playbook -i private.yml render.yml -e "dest_dir=$PWD/.lab/preview"
for file in .lab/preview/*.yml; do
  .lab/bin/kubeadm config validate --config "$file"
done
```

Each host must answer. The privilege check should return 0. Add `--ask-become-pass` to privileged Ansible commands when your sudo policy requires it. Rendered join examples use fake credentials solely for validation. Never use those files to join a machine.

## 5. Deploy

Run only against clean machines reserved for this cluster. This installs software, writes host configuration, changes kernel networking settings and starts services. The playbook requires all hosts and an explicit deployment flag. Ansible check mode cannot reproduce bootstrap and certificate exchange. Use `render.yml` for a preview.

```bash
ansible-playbook -i private.yml cluster.yml -e deploy_summit=true
```

| Phase | Work performed | Acceptance check |
| --- | --- | --- |
| Preflight | Validate topology and Calico checksum. Check OS, hostname, IP, swap and existing project ownership | No unexpected hosts or foreign kubelet identity |
| Edge | Configure HAProxy and Keepalived serially | Exactly one host advertises the VIP |
| Linux | Load overlay, bridge and VXLAN modules. Enable forwarding, configure containerd and install held Kubernetes packages | kubeadm reports the selected patch |
| Bootstrap | Initialize the first control plane. Apply the verified Calico configuration | API ready and first node Ready |
| Join | Add other hosts one at a time with temporary credentials | Each host becomes Ready before the next |
| Verification | Wait for Calico and DNS, check three etcd endpoints, remove the temporary shared certificate Secret | Three healthy member responses and a successful recap |

## 6. Verify from the first control plane

On `cp1`, use the root-owned kubeconfig locally. It grants cluster administration. Keep it off shared devices and issue scoped credentials for normal work.

```bash
sudo kubectl --kubeconfig=/etc/kubernetes/admin.conf get nodes -o wide
sudo kubectl --kubeconfig=/etc/kubernetes/admin.conf get --raw='/readyz?verbose'
sudo kubectl --kubeconfig=/etc/kubernetes/admin.conf -n kube-system get pods -o wide
sudo kubeadm certs check-expiration
```

Expect three control-plane nodes, at least three workers, one running etcd Pod per control plane and a Ready Calico agent on every node. A local check may use a local endpoint. Explicitly test the shared address as well.

```bash
read -rp 'Inventory VIP: ' vip
sudo kubectl --kubeconfig=/etc/kubernetes/admin.conf --server="https://$vip:8443" get --raw=/readyz
```

Run `ip -br address` on both edge hosts. The VIP must appear on exactly one. A TCP connection alone is insufficient because HAProxy may be listening with no healthy backend.

## 7. Optional application check

Copy the tracked `workload.yml` to the first control plane. Confirm the `summit` namespace is unused before creating the example.

```bash
sudo kubectl --kubeconfig=/etc/kubernetes/admin.conf apply -f workload.yml
sudo kubectl --kubeconfig=/etc/kubernetes/admin.conf -n summit rollout status deploy/echo --timeout=180s
sudo kubectl --kubeconfig=/etc/kubernetes/admin.conf -n summit get pods,pdb -o wide
sudo kubectl --kubeconfig=/etc/kubernetes/admin.conf get --raw='/api/v1/namespaces/summit/services/http:echo:http/proxy/hostname'
```

The response should name an `echo-` Pod. Keep the namespace dedicated to this exercise. Delete only the demonstration resources after confirming no other workloads or data have been added to that namespace.

## Reruns and ownership

A joined host with a matching `/etc/summit-owner` marker skips bootstrap and runtime setup. The deployment can still reconcile proxy files and Calico. The marker is an operator safeguard. Verify the actual cluster identity separately. Never point this playbook at an existing shared cluster. A partial bootstrap, divergent package version or stale membership requires investigation before rerunning. See [recovery](recovery.md). There is no automatic reset or teardown for the VM path.
