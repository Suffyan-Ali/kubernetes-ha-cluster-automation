"""Run three isolated loopback members and verify election, replication and restore."""
from contextlib import ExitStack
import json
from pathlib import Path
import socket
import subprocess as sp
import tempfile
import time


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def eventually(check, seconds=35):
    stop = time.monotonic() + seconds
    while time.monotonic() < stop:
        try:
            value = check()
            if value:
                return value
        except (sp.CalledProcessError, sp.TimeoutExpired):
            pass
        time.sleep(0.5)
    raise RuntimeError("Member readiness or election deadline exceeded")


def url(port):
    return f"http://127.0.0.1:{port}"


def allocate():
    with ExitStack() as stack:
        ports = []
        for _ in range(6):
            s = stack.enter_context(socket.socket())
            s.bind(("127.0.0.1", 0))
            ports.append(url(s.getsockname()[1]))
        return ports[:3], ports[3:]


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=6)
        except sp.TimeoutExpired:
            proc.kill()
            proc.wait()


def restore(snapshot, directory):
    status = json.loads(sp.check_output(["etcdutl", "snapshot", "status", str(snapshot), "-w", "json"]))
    require(status["revision"] > 0 and status["totalKey"] > 0, "empty snapshot")
    sp.run(["etcdutl", "snapshot", "restore", str(snapshot), "--data-dir", str(directory)],
           check=True, capture_output=True, timeout=90)
    require((directory / "member/snap/db").stat().st_size > 0, "missing restored data")
    return status["revision"]


def exercise(root, stack):
    clients, peers = allocate()
    initial = ",".join(f"m{i}={p}" for i, p in enumerate(peers))

    def spawn(i, restored=False):
        name = "default" if restored else f"m{i}"
        directory = root / ("restored" if restored else name)
        cluster = f"default={peers[i]}" if restored else initial
        proc = sp.Popen(["etcd", "--name", name, "--data-dir", str(directory),
                         "--listen-client-urls", clients[i], "--advertise-client-urls", clients[i],
                         "--listen-peer-urls", peers[i], "--initial-advertise-peer-urls", peers[i],
                         "--initial-cluster", cluster, "--log-level", "error"],
                        stdout=sp.DEVNULL, stderr=sp.DEVNULL)
        stack.callback(stop, proc)
        return proc

    def ctl(members, *args):
        endpoints = ",".join(clients[i] for i in members)
        return sp.check_output(["etcdctl", "--endpoints=" + endpoints, "--dial-timeout=2s",
                                "--command-timeout=4s", *args], stderr=sp.PIPE, timeout=8, text=True).strip()

    def leader(members):
        rows = json.loads(ctl(members, "endpoint", "status", "-w", "json"))
        leaders = {r["Status"].get("leader", 0) for r in rows}
        if len(rows) != len(members) or len(leaders) != 1 or 0 in leaders:
            return None
        return [clients.index(r["Endpoint"]) for r in rows if r["Status"]["header"]["member_id"] in leaders]

    all_nodes = [0, 1, 2]
    nodes = [spawn(i) for i in all_nodes]
    old = eventually(lambda: leader(all_nodes))[0]
    ctl([old], "put", "shipment", "pending")
    # Abrupt loss of only the process created by this lab.
    nodes[old].kill()
    nodes[old].wait()
    alive = [i for i in all_nodes if i != old]
    new = eventually(lambda: leader(alive))[0]
    require(new != old, "missing leader change")
    ctl([new], "put", "shipment", "committed")
    follower = next(i for i in alive if i != new)
    require(ctl([follower], "get", "shipment", "--print-value-only") == "committed", "replicated write failed")
    print("PASS leader loss and a committed write on two survivors")
    nodes[old] = spawn(old)
    eventually(lambda: leader(all_nodes))
    eventually(lambda: ctl([old], "get", "shipment", "--consistency=s", "--print-value-only") == "committed")
    snapshot = root / "test.db"
    ctl([new], "snapshot", "save", str(snapshot))
    for node in nodes:
        stop(node)
    restore(snapshot, root / "restored")
    spawn(0, restored=True)
    eventually(lambda: ctl([0], "get", "shipment", "--print-value-only") == "committed")
    print("PASS rejoin, snapshot integrity and a read from an isolated restored member")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp, ExitStack() as cleanup:
        exercise(Path(temp), cleanup)
