#!/usr/bin/env bash
# Linux amd64 binaries for validation. Nothing is installed system-wide.
set -euo pipefail
cd "$(dirname "$0")"
[[ "$(uname -sm)" == "Linux x86_64" ]] || { echo "Linux amd64 required"; exit 1; }
umask 077
mkdir -p .lab/bin
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
get() {
  curl -fsSL --retry 3 --max-time 200 "$1" -o "$tmp/$2"
  echo "$3  $tmp/$2" | sha256sum -c -
}
get https://github.com/kubernetes-sigs/kind/releases/download/v0.33.0/kind-linux-amd64 kind \
  aee6151561422756b764a4ae28e7f44cda5af5a9eead3cc9985112b1de8d8e0d
get https://dl.k8s.io/release/v1.35.8/bin/linux/amd64/kubectl kubectl \
  874d5e72dbb819f43cff16bcd1e4f8bac5b7f2361fe1e55049b0a6c676fb0cbf
get https://dl.k8s.io/release/v1.35.12/bin/linux/amd64/kubeadm kubeadm \
  48d419b85369608161a12a5fdc1a2fc5715613541d9accbd85ebd085d08e6de6
get https://github.com/etcd-io/etcd/releases/download/v3.6.6/etcd-v3.6.6-linux-amd64.tar.gz etcd.tgz \
  887afaa4a99f22d802ccdfbe65730a5e79aa5c9ce2c8799c67e9d804c50ecedb
install -m 0700 "$tmp"/{kind,kubectl,kubeadm} .lab/bin/
tar xzf "$tmp/etcd.tgz" -C .lab/bin --strip-components=1 etcd-v3.6.6-linux-amd64/etcd{,ctl,utl}
echo 'Checksums verified. Run export PATH="$PWD/.lab/bin:$PATH"'
