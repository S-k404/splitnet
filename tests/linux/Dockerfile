# A Linux box for tests/linux/e2e.sh: the daemon's real routing, with fake Wi-Fi, phone and Proton
# networks in network namespaces. sing-box comes from the host (see the script).
FROM debian:stable-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 iproute2 curl procps ca-certificates \
    && rm -rf /var/lib/apt/lists/*
