FROM ubuntu:24.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    haproxy keepalived iproute2 procps sysvinit-utils && rm -rf /var/lib/apt/lists/*
CMD ["sleep", "infinity"]
