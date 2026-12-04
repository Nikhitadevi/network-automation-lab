TOPO := lab/netauto.clab.yml
IMAGE := netauto/frr-ssh:10.6.2

# LAB_USER / LAB_PASSWORD live in .env (gitignored); see .env.example
-include .env
export

ROUTERS := r1 r2 r3 r4
HOST_UID := $(shell id -u)
HOST_GID := $(shell id -g)

.PHONY: help lab-image lab-up lab-down lab-inspect lab-ping lab-save

help:
	@echo "lab-image    build the FRR+SSH router image"
	@echo "lab-up       build image and deploy the containerlab topology"
	@echo "lab-down     destroy the lab"
	@echo "lab-inspect  list lab nodes and management IPs"
	@echo "lab-ping     ping every link from inside the lab"
	@echo "lab-save     write memory on every router into lab/configs/"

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

# FRR saves frr.conf as its own user with mode 600; hand the bind-mounted
# file back to the host user so it stays readable and committable.
lab-save:
	@for r in $(ROUTERS); do \
		docker exec clab-netauto-$$r vtysh -c 'write memory' >/dev/null 2>&1; \
		docker exec clab-netauto-$$r sh -c 'chown $(HOST_UID):$(HOST_GID) /etc/frr/frr.conf && chmod 644 /etc/frr/frr.conf'; \
		echo "saved lab/configs/$$r/frr.conf"; \
	done
