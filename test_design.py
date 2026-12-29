import copy
import json
from pathlib import Path
import unittest

import yaml
from prepare import validate, calico


class DesignTests(unittest.TestCase):
    def setUp(self):
        self.inventory = yaml.safe_load(Path("inventory.yml").read_text())
        self.groups = self.inventory["all"]["children"]
        self.settings = self.inventory["all"]["vars"]
        self.output = Path(".lab/rendered")

    def test_valid(self):
        self.assertEqual(validate(self.inventory), self.settings)

    def test_duplicate_address(self):
        self.settings["api_vip"] = self.groups["control"]["hosts"]["cp1"]["ansible_host"]
        with self.assertRaisesRegex(ValueError, "duplicate"):
            validate(self.inventory)

    def test_no_overlapping_routes(self):
        self.settings["service_cidr"] = self.settings["pod_cidr"]
        with self.assertRaisesRegex(ValueError, "overlapping"):
            validate(self.inventory)

    def test_minimum_membership(self):
        for group in ("control", "workers", "balancers"):
            case = copy.deepcopy(self.inventory)
            case["all"]["children"][group]["hosts"].popitem()
            with self.assertRaises(ValueError):
                validate(case)

    def test_priority_tie(self):
        edges = self.groups["balancers"]["hosts"]
        edges["edge2"]["priority"] = edges["edge1"]["priority"]
        with self.assertRaisesRegex(ValueError, "priorities"):
            validate(self.inventory)

    def test_control_and_worker_trust(self):
        endpoint = self.settings["api_vip"] + ":8443"
        for role in ("control", "workers"):
            for name in self.groups[role]["hosts"]:
                docs = list(yaml.safe_load_all((self.output / (name + ".yml")).read_text()))
                if name == "cp1":
                    self.assertEqual(docs[1]["controlPlaneEndpoint"], endpoint)
                    self.assertIn(self.settings["api_vip"], docs[1]["apiServer"]["certSANs"])
                    self.assertEqual(docs[2]["cgroupDriver"], "systemd")
                else:
                    self.assertEqual("controlPlane" in docs[0], role == "control")
                    boot = docs[0]["discovery"]["bootstrapToken"]
                    self.assertEqual(boot["apiServerEndpoint"], endpoint)
                    self.assertRegex(boot["caCertHashes"][0], "^sha256:[a-f0-9]{64}$")

    def test_edges(self):
        for edge, cfg in self.groups["balancers"]["hosts"].items():
            ha = (self.output / (edge + "-haproxy.cfg")).read_text()
            vr = (self.output / (edge + "-keepalived.conf")).read_text()
            self.assertIn("/readyz", ha)
            self.assertEqual(ha.count("    server "), 3)
            for node in self.groups["control"]["hosts"].values():
                self.assertIn(node["ansible_host"] + ":6443", ha)
            self.assertIn("unicast_src_ip " + cfg["ansible_host"], vr)
            self.assertIn(self.settings["api_vip"] + "/", vr)
            self.assertIn("track_script", vr)

    def test_calico_pin_and_pool(self):
        with self.assertRaisesRegex(ValueError, "checksum"):
            calico(b"changed", self.settings["pod_cidr"])
        resources = json.loads(Path(".lab/calico.json").read_text())["items"]
        ds = next(o for o in resources if o["kind"] == "DaemonSet" and o["metadata"]["name"] == "calico-node")
        c = next(c for c in ds["spec"]["template"]["spec"]["containers"] if c["name"] == "calico-node")
        env = {e["name"]: e.get("value") for e in c["env"]}
        self.assertEqual(env["CALICO_IPV4POOL_CIDR"], self.settings["pod_cidr"])
        self.assertEqual(env["CALICO_IPV4POOL_VXLAN"], "Always")
        self.assertEqual(env["CALICO_IPV4POOL_IPIP"], "Never")

    def test_disruption_budget(self):
        ns, deployment, service, budget = list(yaml.safe_load_all(Path("workload.yml").read_text()))
        labels = deployment["spec"]["template"]["metadata"]["labels"]
        self.assertEqual(labels, service["spec"]["selector"])
        self.assertEqual(labels, budget["spec"]["selector"]["matchLabels"])
        self.assertEqual(deployment["spec"]["replicas"] - budget["spec"]["minAvailable"], 1)
        self.assertEqual(ns["metadata"]["labels"]["pod-security.kubernetes.io/enforce"], "restricted")
