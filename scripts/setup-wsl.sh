#!/usr/bin/env bash
# One-time setup for the lab host (Ubuntu 24.04 on WSL2).
# Installs Docker Engine (docker-ce) and Containerlab. Safe to re-run.
set -euo pipefail

log() { printf '\n==> %s\n' "$*"; }

if ! command -v /usr/bin/docker >/dev/null 2>&1; then
    log "Installing Docker Engine from download.docker.com"
    sudo apt-get update
    sudo apt-get install -y ca-certificates curl
    sudo install -m 0755 -d /etc/apt/keyrings
    sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
    sudo chmod a+r /etc/apt/keyrings/docker.asc
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
        | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
    sudo apt-get update
    sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin
else
    log "Docker Engine already installed: $(/usr/bin/docker --version)"
fi

log "Enabling the docker service"
sudo systemctl enable --now docker

if ! id -nG "$USER" | grep -qw docker; then
    log "Adding $USER to the docker group (takes effect after 'wsl --shutdown')"
    sudo usermod -aG docker "$USER"
fi

if ! command -v containerlab >/dev/null 2>&1; then
    log "Installing Containerlab"
    bash -c "$(curl -sL https://get.containerlab.dev)"
else
    log "Containerlab already installed"
fi

log "Installing Python venv support"
sudo apt-get install -y python3-venv python3-pip

log "Done. Versions:"
/usr/bin/docker --version
containerlab version | head -n 3
