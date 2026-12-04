TOPO := lab/netauto.clab.yml
IMAGE := netauto/frr-ssh:10.6.2
PY := .venv/bin/python

# LAB_USER / LAB_PASSWORD live in .env (gitignored); see .env.example
-include .env
export

.PHONY: help venv lab-image lab-up lab-down lab-inspect lab-ping generate diff push verify

help:
	@echo "venv         create .venv and install requirements"
	@echo "lab-image    build the FRR+SSH router image"
	@echo "lab-up       build image and deploy the containerlab topology"
	@echo "lab-down     destroy the lab"
	@echo "lab-inspect  list lab nodes and management IPs"
	@echo "lab-ping     ping every link from inside the lab"
	@echo "generate     render configs from inventory/ into output/configs/"
	@echo "diff         show what a push would change (dry run)"
	@echo "push         push rendered configs, save, then verify (waits up to 60s)"
	@echo "verify       check OSPF neighbours and routes against the desired state"

venv:
	python3 -m venv .venv
	$(PY) -m pip install -q -r requirements.txt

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

verify:
	$(PY) -m src.verify
