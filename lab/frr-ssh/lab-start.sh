#!/bin/bash
# Container entrypoint: set the automation user's password from the
# environment, start sshd, then hand over to FRR's normal startup.
# With no LAB_PASSWORD the account stays locked and SSH login is refused.
set -e

# The startup config is bind-mounted read-only from the repo. Copy it so
# "write memory" changes only the container, never the repo file.
if [ -f /etc/frr/startup.conf ]; then
    cp /etc/frr/startup.conf /etc/frr/frr.conf
    chown frr:frr /etc/frr/frr.conf
    chmod 600 /etc/frr/frr.conf
fi

if [ -n "${LAB_PASSWORD:-}" ]; then
    echo "automation:${LAB_PASSWORD}" | chpasswd
fi

/usr/sbin/sshd

exec /usr/lib/frr/docker-start
