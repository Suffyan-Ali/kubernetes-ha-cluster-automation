"""Disposable six-node Kubernetes failure drills on a local Linux Docker engine."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import subprocess as sp
import tempfile
import time
from urllib.parse import urlparse

import yaml
from prepare import validate, require, LAB
from quorum import restore

ROOT = Path(__file__).resolve().parent
NODE = "kindest/node:v1.35.8@sha256:07b2536e30b803ed61d1677a79df6115f798ce64c80f9e22f6ed45afd09323c0"
NAME = "summit-" + secrets.token_hex(5)
EDGES = [NAME + "-edge1", NAME + "-edge2"]
VIP = "172.30.61.240"
LAN = "172.30.61.0/24"
EVIDENCE = []


def run(*args, timeout=120, live=False, body=None):
    result = sp.run(args, text=True, input=body, timeout=timeout, capture_output=not live)
    if result.returncode:
        raise RuntimeError(f"{' '.join(str(x) for x in args[:6])}: " + (result.stderr or result.stdout or "")[-650:])
    return (result.stdout or "").strip()


def docker(*args, **kwargs):
    return run("docker", *args, **kwargs)


def k(*args, vip=False, **kwargs):
    override = [f"--server=https://{VIP}:8443", "--tls-server-name=kubernetes.default.svc",
                "--request-timeout=6s"] if vip else []
    return run("kubectl", "--context", "kind-" + NAME, *override, *args, **kwargs)


def wait(label, probe, seconds=70):
    end = time.monotonic() + seconds
    reason = "condition stayed false"
    while time.monotonic() < end:
        try:
            result = probe()
            if result:
                return result
        except (RuntimeError, sp.TimeoutExpired) as error:
            reason = str(error)[-350:]
        time.sleep(1)
    raise RuntimeError(f"Timed out waiting for {label}. {reason}")


def record(control, value):
    print(f"PASS {control} — {value}", flush=True)
    EVIDENCE.append((control, value))


def create(stack, tmp):
    spec = {"kind": "Cluster", "apiVersion": "kind.x-k8s.io/v1alpha4",
            "networking": {"disableDefaultCNI": True, "podSubnet": "10.244.0.0/16"},
            "nodes": [{"role": role} for role in ["control-plane"] * 3 + ["worker"] * 3]}
    config = tmp / "kind.json"
    config.write_text(json.dumps(spec))
    docker("network", "create", "--subnet", LAN, NAME)
    stack.callback(docker, "network", "rm", NAME)
    docker("build", "-q", "-f", "Edge.Dockerfile", "-t", NAME, ".", timeout=300)
    stack.callback(docker, "image", "rm", NAME)
    stack.callback(run, "kind", "delete", "cluster", "--name", NAME, timeout=180, live=True)
    run("kind", "create", "cluster", "--name", NAME, "--config", config, "--image", NODE,
        "--kubeconfig", os.environ["KUBECONFIG"], timeout=600, live=True)
    k("apply", "--server-side", "--field-manager=summit", "-f", LAB / "calico.json")
    k("-n", "kube-system", "rollout", "status", "daemonset/calico-node", "--timeout=400s", timeout=420, live=True)
    k("wait", "--for=condition=Ready", "nodes", "--all", "--timeout=200s", timeout=220)
    k("-n", "kube-system", "rollout", "status", "deployment/coredns", "--timeout=180s", timeout=200)
    items = json.loads(k("get", "nodes", "-o", "json"))["items"]
    nodes = {n["metadata"]["name"]: n["metadata"]["labels"] for n in items}
    cp = sorted(n for n in nodes if "node-role.kubernetes.io/control-plane" in nodes[n])
    require(len(cp) == 3 and len(nodes) == 6 and all(n.startswith(NAME + "-") for n in nodes), "unexpected nodes")
    require(int(k("-n", "kube-system", "get", "ds", "calico-node", "-o", "jsonpath={.status.numberReady}")) == 6,
            "missing Calico agents")
    record("Cluster", "3 control planes, 3 workers and 6 Ready Calico agents")
    return cp, sorted(set(nodes) - set(cp))


def address(container):
    data = json.loads(docker("inspect", container))[0]
    return data["NetworkSettings"]["Networks"][NAME]["IPAddress"]


def launch_edges(stack, tmp, cp, workers):
    inventory = yaml.safe_load(Path("inventory.yml").read_text())
    cfg = inventory["all"]
    cfg["vars"].update(api_vip=VIP, lan=LAN)
    for key, names in (("control", cp), ("workers", workers)):
        for entry, name in zip(cfg["children"][key]["hosts"].values(), names, strict=True):
            entry["ansible_host"] = address(name)
    for name, entry in zip(EDGES, cfg["children"]["balancers"]["hosts"].values(), strict=True):
        docker("run", "-d", "--init", "--network", NAME, "--name", name, "--cap-add=NET_ADMIN", NAME)
        stack.callback(docker, "rm", "-f", name)
        entry.update(ansible_host=address(name), interface="eth0")
    validate(inventory)
    path = tmp / "inventory.yml"
    path.write_text(yaml.safe_dump(inventory, sort_keys=False))
    run("ansible-playbook", "-i", path, "render.yml", "--limit", "balancers",
        "-e", "dest_dir=" + str(tmp), live=True)
    for i, edge in enumerate(EDGES, start=1):
        for cfgfile in ("haproxy.cfg", "keepalived.conf"):
            docker("cp", tmp / f"edge{i}-{cfgfile}", edge + ":/etc/" + cfgfile)
        docker("exec", edge, "haproxy", "-c", "-f", "/etc/haproxy.cfg")
        docker("exec", edge, "keepalived", "-t", "-f", "/etc/keepalived.conf")
        docker("exec", edge, "haproxy", "-D", "-f", "/etc/haproxy.cfg")
        wait("HAProxy process", lambda: docker("exec", edge, "/usr/bin/pgrep", "-x", "-r", "S,R,D", "haproxy"), 10)
        docker("exec", "-d", edge, "sh", "-c",
               "exec keepalived -n -l -D -f /etc/keepalived.conf >/var/log/vrrp.log 2>&1")
    wait("single primary VIP owner", lambda: owners() == [EDGES[0]], 30)
    print("Primary balancer owns the VIP", flush=True)
    wait("primary VIP", lambda: owners() == [EDGES[0]] and ready())
    require(all(docker("exec", e, "pgrep", "-x", "-r", "S,R,D", "haproxy") for e in EDGES), "missing proxy")
    record("API endpoint", "Both proxy configurations validated. One VIP owner and a verified TLS response")


def owners():
    return [edge for edge in EDGES if VIP + "/" in docker("exec", edge, "ip", "-4", "-o", "addr", "show", "eth0")]


def ready():
    return k("get", "--raw=/readyz", vip=True) == "ok"


def write_read(key):
    value = secrets.token_hex(6)
    obj = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": key, "namespace": "summit"},
           "data": {"marker": value}}

    def verify():
        k("apply", "-f", "-", body=json.dumps(obj), vip=True)
        return k("-n", "summit", "get", "configmap", key, "-o", "jsonpath={.data.marker}", vip=True) == value

    wait(f"VIP write/read {key}", verify, 60)


def fail_edge():
    docker("exec", EDGES[0], "pkill", "-x", "haproxy")
    try:
        wait("standby takeover", lambda: owners() == [EDGES[1]] and ready())
        write_read("after-edge-loss")
        require(owners() == [EDGES[1]], "unstable VIP ownership")
        record("VRRP failover", "Stopped the primary HAProxy, observed exclusive standby ownership and read back a new write")
    finally:
        docker("exec", EDGES[0], "haproxy", "-D", "-f", "/etc/haproxy.cfg")
    wait("primary recovery", lambda: owners() == [EDGES[0]] and ready())


def etcd(node, *args, targets="https://127.0.0.1:2379"):
    return k("-n", "kube-system", "exec", "etcd-" + node, "--", "etcdctl",
             "--endpoints=" + targets, "--cacert=/etc/kubernetes/pki/etcd/ca.crt",
             "--cert=/etc/kubernetes/pki/etcd/healthcheck-client.crt",
             "--key=/etc/kubernetes/pki/etcd/healthcheck-client.key", *args, timeout=25)


def leader(nodes):
    by_ip = {address(n): n for n in nodes}
    targets = ",".join(f"https://{ip}:2379" for ip in by_ip)
    data = json.loads(etcd(nodes[0], "endpoint", "status", "-w", "json", targets=targets))
    ids = {r["Status"]["header"]["member_id"] for r in data}
    winners = {r["Status"].get("leader", 0) for r in data}
    if len(ids) != len(nodes) or len(winners) != 1 or not winners <= ids:
        return None
    return next(by_ip[urlparse(r["Endpoint"]).hostname] for r in data if r["Status"]["header"]["member_id"] in winners)


def fail_control(cp):
    previous = wait("initial etcd leader", lambda: leader(cp))
    others = [n for n in cp if n != previous]
    docker("pause", previous)
    try:
        wait("surviving etcd quorum", lambda: leader(others))
        wait("API after control-plane loss", ready)
        write_read("after-leader-loss")
        require(docker("inspect", "-f", "{{.State.Paused}}", previous) == "true", "fault ended too early")
        record("Control-plane failure", "Paused the etcd leader node. The surviving pair elected a leader and committed a new API write")
    finally:
        docker("unpause", previous)
    wait("recovered three-member quorum", lambda: leader(cp))
    wait("all etcd members healthy", lambda: etcd(cp[0], "endpoint", "health", "--cluster", "-w", "json"))
    k("wait", "--for=condition=Ready", "nodes", "--all", "--timeout=120s", timeout=135)
    record("Recovery", "All three etcd endpoints healthy and six Kubernetes nodes Ready")


def snapshot(cp, tmp):
    path = "/var/lib/etcd/" + NAME + ".db"
    etcd(cp[0], "snapshot", "save", path)
    backup = tmp / "snapshot.db"
    docker("cp", cp[0] + ":" + path, backup)
    revision = restore(backup, tmp / "restore")
    record("Backup", f"Restored the live snapshot into a separate data directory at revision {revision}")


def echo():
    return k("get", "--raw=/api/v1/namespaces/summit/services/http:echo:http/proxy/hostname", vip=True).startswith("echo-")


def placements():
    items = json.loads(k("-n", "summit", "get", "pods", "-l", "app=echo", "-o", "json"))["items"]
    return {p["metadata"]["uid"]: p["spec"]["nodeName"] for p in items if "deletionTimestamp" not in p["metadata"]
            and any(c["type"] == "Ready" and c["status"] == "True" for c in p["status"].get("conditions", []))}


def drain(workers):
    before = wait("three healthy replicas", lambda: (p if len(p := placements()) == 3 else None))
    worker = next(n for n in workers if n in before.values())
    wait("disruption allowance", lambda: int(k("-n", "summit", "get", "pdb", "echo", "-o",
                                               "jsonpath={.status.disruptionsAllowed}") or 0) > 0)
    try:
        k("drain", worker, "--ignore-daemonsets", "--delete-emptydir-data", "--timeout=180s", timeout=210, live=True)
        after = wait("replacement Pods", lambda: (p if len(p := placements()) == 3 and worker not in p.values() else None))
        require(set(before) - set(after), "no Pod was replaced")
        wait("application after drain", echo)
    finally:
        k("uncordon", worker)
    require(k("get", "node", worker, "-o", "jsonpath={.spec.unschedulable}") != "true", "worker still cordoned")
    record("Maintenance", "Drained an occupied worker under a PDB, verified 3 Ready replicas and an HTTP response, then uncordoned")


def diagnostics():
    for args in [("get", "nodes", "-o", "wide"), ("get", "pods", "-A", "-o", "wide"),
                 ("get", "events", "-A", "--sort-by=.metadata.creationTimestamp")]:
        try:
            print("\n".join(k(*args, timeout=12).splitlines()[-22:]))
        except Exception as error:
            print(str(error)[:180])
    for edge in EDGES:
        try:
            print(edge, docker("exec", edge, "ip", "-br", "addr"), docker("exec", edge, "ps", "-eo", "stat,comm"))
            print(docker("exec", edge, "tail", "-30", "/var/log/vrrp.log"))
        except RuntimeError:
            pass


def main():
    os.chdir(ROOT)
    os.umask(0o077)
    os.environ["PATH"] = str(LAB / "bin") + ":" + os.environ["PATH"]
    require((LAB / "calico.json").is_file(), "run bash check.sh first")
    context = json.loads(docker("context", "inspect"))[0]
    require(context["Endpoints"]["docker"]["Host"].startswith("unix://") and not os.environ.get("DOCKER_HOST"),
            "use a local Docker context without DOCKER_HOST")
    print("Disposable cluster and network:", NAME, flush=True)
    os.environ["KIND_EXPERIMENTAL_DOCKER_NETWORK"] = NAME
    os.environ["KIND_EXPERIMENTAL_PROVIDER"] = "docker"
    with tempfile.TemporaryDirectory(dir=LAB) as workspace, ExitStack() as stack:
        tmp = Path(workspace)
        os.environ["KUBECONFIG"] = str(tmp / "config")
        try:
            cp, workers = create(stack, tmp)
            launch_edges(stack, tmp, cp, workers)
            k("apply", "-f", "workload.yml")
            k("-n", "summit", "rollout", "status", "deployment/echo", "--timeout=180s", timeout=200, live=True)
            wait("initial application response", echo)
            fail_edge()
            fail_control(cp)
            snapshot(cp, tmp)
            drain(workers)
        except Exception:
            diagnostics()
            raise
    record("Cleanup", "Removed both proxies, the kind cluster, the dedicated network and temporary credential files")
    table = "## High availability drills\n\n| Check | Observation |\n| --- | --- |\n"
    table += "".join(f"| {key} | {value} |\n" for key, value in EVIDENCE)
    table += "\nSix kind nodes on one Docker host. VM installation and hardware failure domains are outside this test.\n"
    (LAB / "results.md").write_text(table)
    print(table)


if __name__ == "__main__":
    main()
