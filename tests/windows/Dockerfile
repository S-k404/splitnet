# PowerShell 7 on Debian, native on both x64 and arm64 (Microsoft's own image has no arm64 build).
FROM debian:stable-slim
ARG TARGETARCH
ARG PWSH=7.4.6
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl libicu-dev \
    && arch=$([ "$TARGETARCH" = arm64 ] && echo arm64 || echo x64) \
    && curl -fsSL "https://github.com/PowerShell/PowerShell/releases/download/v$PWSH/powershell-$PWSH-linux-$arch.tar.gz" -o /tmp/pwsh.tgz \
    && mkdir -p /opt/pwsh && tar -xzf /tmp/pwsh.tgz -C /opt/pwsh && chmod +x /opt/pwsh/pwsh && ln -s /opt/pwsh/pwsh /usr/local/bin/pwsh \
    && rm -rf /tmp/pwsh.tgz /var/lib/apt/lists/*
ENV POWERSHELL_TELEMETRY_OPTOUT=1
