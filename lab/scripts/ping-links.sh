#!/usr/bin/env bash
# Ping the far end of every point-to-point link from inside the lab.
# Exits non-zero if any ping fails.
set -uo pipefail

LAB=${LAB:-netauto}

# node  target-ip     description
CHECKS=(
    "r1 10.0.12.2   r1->r2"
    "r2 10.0.23.2   r2->r3"
    "r3 10.0.34.2   r3->r4"
    "r4 10.0.14.1   r4->r1"
    "h1 192.168.1.1 h1->r1"
    "h2 192.168.2.1 h2->r3"
)

failed=0
for check in "${CHECKS[@]}"; do
    read -r node ip desc <<<"$check"
    if docker exec "clab-${LAB}-${node}" ping -c 2 -W 1 "$ip" >/dev/null 2>&1; then
        printf 'PASS  %-8s %s\n' "$desc" "$ip"
    else
        printf 'FAIL  %-8s %s\n' "$desc" "$ip"
        failed=$((failed + 1))
    fi
done

echo "${#CHECKS[@]} checks, ${failed} failed"
exit $((failed > 0))
