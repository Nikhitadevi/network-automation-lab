TOPO := lab/netauto.clab.yml
IMAGE := netauto/frr-ssh:10.6.2

# LAB_USER / LAB_PASSWORD live in .env (gitignored); see .env.example
-include .env
export

.PHONY: help lab-image lab-up lab-down lab-inspect lab-ping

help:
	@echo "lab-image    build the FRR+SSH router image"
	@echo "lab-up       build image and deploy the containerlab topology"
	@echo "lab-down     destroy the lab"
	@echo "lab-inspect  list lab nodes and management IPs"
	@echo "lab-ping     ping every link from inside the lab"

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
