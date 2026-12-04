# FRR with an SSH server so routers can be managed like real devices:
# SSH to the management IP, land directly in vtysh (the FRR CLI).
FROM quay.io/frrouting/frr:10.6.2

RUN apk add --no-cache openssh-server \
    && ssh-keygen -A \
    && echo /usr/bin/vtysh >> /etc/shells \
    && adduser -D -s /usr/bin/vtysh -G frrvty automation \
    && : > /etc/motd   # no stock Alpine welcome text; the vtysh banner is the login banner

COPY sshd_lab.conf /etc/ssh/sshd_config.d/lab.conf
COPY --chmod=755 lab-start.sh /usr/lib/frr/lab-start

CMD ["/usr/lib/frr/lab-start"]
