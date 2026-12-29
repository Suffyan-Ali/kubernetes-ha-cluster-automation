#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
export PATH="$PWD/.lab/bin:$PATH"
export ANSIBLE_PYTHON_INTERPRETER=auto_silent
umask 077
python3 prepare.py inventory.yml "$@"
ansible-playbook -i inventory.yml cluster.yml --syntax-check
ansible-playbook -i inventory.yml render.yml
for file in .lab/rendered/*.yml; do
  kubeadm config validate --config "$file"
done
python3 -m unittest -v
python3 -u quorum.py
