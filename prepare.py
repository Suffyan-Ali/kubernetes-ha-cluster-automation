"""Validate the inventory and build Calico's VXLAN installation manifest locally."""
import argparse
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import urllib.request

import yaml

CALICO = "https://raw.githubusercontent.com/projectcalico/calico/v3.33.1/manifests/calico.yaml"
DIGEST = "3368e62807b949438842e31f46c9b6df741731b4c755d0a622dd062b2cb20495"
LAB = Path(__file__).resolve().parent / ".lab"


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def validate(doc):
    root = doc["all"]
    v = root["vars"]
    groups = {k: g["hosts"] for k, g in root["children"].items()}
    require(set(groups) == {"balancers", "control", "workers"}, "unexpected inventory groups")
    require(len(groups["control"]) == 3 and len(groups["workers"]) >= 3, "need three control nodes and at least three workers")
    require(len(groups["balancers"]) == 2, "need exactly two balancers")
    require(re.fullmatch(r"1\.35\.[0-9]+", str(v["kubernetes_version"])), "expected a 1.35 patch release")
    require(1 <= v["router_id"] <= 255, "invalid VRRP ID")
    nets = [ipaddress.IPv4Network(v[key]) for key in ("lan", "pod_cidr", "service_cidr")]
    lan, pods, services = nets
    require(not (lan.overlaps(pods) or lan.overlaps(services) or services.overlaps(pods)), "overlapping networks")
    require(pods.prefixlen == 16 and 12 <= services.prefixlen <= 24, "use /16 Pods and /12 to /24 Services")
    names, ips, priorities = set(), {v["api_vip"]}, set()
    for role, hosts in groups.items():
        for name, cfg in hosts.items():
            require(name not in names and len(name) <= 63 and re.fullmatch(r"[a-z][a-z0-9-]*[a-z0-9]", name),
                    "invalid or duplicate host name")
            names.add(name)
            require(cfg["ansible_host"] not in ips, "duplicate IP or VIP collision")
            ips.add(cfg["ansible_host"])
            if role == "balancers":
                require(re.fullmatch(r"[a-zA-Z0-9_.-]{1,15}", cfg["interface"]), "invalid interface")
                require(1 <= cfg["priority"] <= 254, "invalid priority")
                priorities.add(cfg["priority"])
    require(len(priorities) == 2, "balancers must use different priorities")
    for item in ips:
        addr = ipaddress.IPv4Address(item)
        require(addr in lan and addr not in (lan.network_address, lan.broadcast_address), "address outside usable LAN")
    return v


def calico(data, pool):
    require(hashlib.sha256(data).hexdigest() == DIGEST, "Calico manifest checksum mismatch")
    docs = [obj for obj in yaml.load_all(data, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)) if obj]
    for obj in docs:
        obj.pop("status", None)  # status belongs to the API server
    index = {(m["kind"], m["metadata"]["name"]): m for m in docs}
    index["ConfigMap", "calico-config"]["data"]["calico_backend"] = "vxlan"
    containers = index["DaemonSet", "calico-node"]["spec"]["template"]["spec"]["containers"]
    node = next(c for c in containers if c["name"] == "calico-node")
    overrides = {"IP_AUTODETECTION_METHOD": "kubernetes-internal-ip", "CLUSTER_TYPE": "k8s",
                 "CALICO_IPV4POOL_CIDR": pool, "CALICO_IPV4POOL_IPIP": "Never", "CALICO_IPV4POOL_VXLAN": "Always"}
    node["env"] = [e for e in node["env"] if e["name"] not in overrides]
    node["env"].extend({"name": k, "value": val} for k, val in overrides.items())
    for probe in ("livenessProbe", "readinessProbe"):
        check = node[probe]["exec"]
        check["command"] = [arg for arg in check["command"] if not arg.startswith("--bird-")]
    return {"apiVersion": "v1", "kind": "List", "items": docs}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("inventory", type=Path)
    parser.add_argument("--source", type=Path, help="previously downloaded upstream manifest")
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    cfg = validate(yaml.safe_load(args.inventory.read_text()))
    print("Inventory topology validated")
    if not args.check_only:
        LAB.mkdir(mode=0o700, exist_ok=True)
        if args.source:
            data = args.source.read_bytes()
        else:
            with urllib.request.urlopen(CALICO, timeout=60) as response:
                data = response.read()
        result = calico(data, cfg["pod_cidr"])
        (LAB / "calico.json").write_text(json.dumps(result))
        print(f"Calico SHA-256 verified. Rendered {len(result['items'])} objects for {cfg['pod_cidr']}")
