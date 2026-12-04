#!/bin/bash
# Container entrypoint: set the automation user's password from the
# environment, start sshd, then hand over to FRR's normal startup.
# With no LAB_PASSWORD the account stays locked and SSH login is refused.
set -e

if [ -n "${LAB_PASSWORD:-}" ]; then
    echo "automation:${LAB_PASSWORD}" | chpasswd
fi

/usr/sbin/sshd

exec /usr/lib/frr/docker-start
