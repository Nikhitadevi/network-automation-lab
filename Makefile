TOPO := lab/netauto.clab.yml
IMAGE := netauto/frr-ssh:10.6.2
PY := .venv/bin/python

# LAB_USER / LAB_PASSWORD live in .env (gitignored); see .env.example
-include .env
export

.PHONY: help venv lab-image lab-up lab-down lab-inspect lab-ping generate diff push push-replace verify \
	backup backup-list backup-diff compliance rollback \
	ansible-deps ansible-provision ansible-check ansible-verify test lint report

help:
	@echo "venv         create .venv and install requirements"
	@echo "lab-image    build the FRR+SSH router image"
	@echo "lab-up       build image and deploy the containerlab topology"
	@echo "lab-down     destroy the lab"
	@echo "lab-inspect  list lab nodes and management IPs"
	@echo "lab-ping     ping every link from inside the lab"
	@echo "generate     render configs from inventory/ into output/configs/"
	@echo "diff         show what a push would change (dry run)"
	@echo "push         push rendered configs (merge), save, then verify (waits up to 60s)"
	@echo "push-replace like push, but also remove config not in the desired state"
	@echo "verify       check OSPF neighbours and routes against the desired state"
	@echo "backup       save running configs to backups/<timestamp>/ and commit them"
	@echo "backup-list  list saved backups"
	@echo "backup-diff  diff the last two backups"
	@echo "compliance   check policy rules and drift from the desired state"
	@echo "rollback     remove drift (back to the desired state), then verify"
	@echo "report       HTML + Markdown report of the live network -> output/report/"
	@echo "ansible-deps       install the pinned Ansible collections"
	@echo "ansible-provision  push + verify with Ansible (same YAML and template)"
	@echo "ansible-check      Ansible dry run: --check --diff"
	@echo "ansible-verify     verify with Ansible"
	@echo "test         unit tests (no lab needed)"
	@echo "lint         ruff"

venv:
	python3 -m venv .venv
	$(PY) -m pip install -q -r requirements-dev.txt

test:
	$(PY) -m pytest

lint:
	.venv/bin/ruff check .

lab-image:
	docker build -q -t $(IMAGE) lab/frr-ssh

lab-up: lab-image
	@test -n "$(LAB_PASSWORD)" || (echo "LAB_PASSWORD is not set; copy .env.example to .env" && exit 1)
	containerlab deploy -t $(TOPO) --reconfigure

lab-down:
	containerlab destroy -t $(TOPO) --cleanup

lab-inspect:
	containerlab inspect -t $(TOPO)

lab-ping:
	bash lab/scripts/ping-links.sh

generate:
	$(PY) -m src.generate

diff:
	$(PY) -m src.push --dry-run

push:
	$(PY) -m src.push
	$(PY) -m src.verify --wait 60

push-replace:
	$(PY) -m src.push --replace
	$(PY) -m src.verify --wait 60

verify:
	$(PY) -m src.verify

backup:
	$(PY) -m src.backup run --commit

backup-list:
	$(PY) -m src.backup list

backup-diff:
	$(PY) -m src.backup diff

compliance:
	$(PY) -m src.compliance

rollback:
	$(PY) -m src.compliance --rollback
	$(PY) -m src.verify --wait 60

report:
	$(PY) -m src.report

ANSIBLE := cd ansible && ../.venv/bin/ansible-playbook

ansible-deps:
	cd ansible && ../.venv/bin/ansible-galaxy collection install -r requirements.yml -p collections

ansible-provision:
	$(ANSIBLE) provision.yml

ansible-check:
	$(ANSIBLE) provision.yml --check --diff

ansible-verify:
	$(ANSIBLE) verify.yml
