# Hermes sandbox image for the agent company: upstream desktop sandbox + career tooling.
# Build (as hermes, rootless docker):  scripts/build-sandbox.sh
# Used via terminal.docker_image = hermes-sandbox-company:latest
FROM nousresearch/hermes-sandbox:desktop

RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      texlive-latex-base texlive-latex-recommended texlive-latex-extra texlive-fonts-recommended \
      texlive-fonts-extra lmodern latexmk \
      pandoc poppler-utils ffmpeg sqlite3 gh jq ripgrep \
    && rm -rf /var/lib/apt/lists/*

# blogwatcher-cli (feed monitor for tech-blog intelligence), pinned release + checksum
ARG BLOGWATCHER_VERSION=v0.2.1
ARG BLOGWATCHER_SHA256=d2f734157bbc292e77668cfbb3ad25bc4e3a6246b24949deb5d5aa8aeb7b6780
RUN curl -fsSL -o /tmp/bw.tgz "https://github.com/JulienTant/blogwatcher-cli/releases/download/${BLOGWATCHER_VERSION}/blogwatcher-cli_linux_arm64.tar.gz" \
    && echo "${BLOGWATCHER_SHA256}  /tmp/bw.tgz" | sha256sum -c - \
    && tar -xzf /tmp/bw.tgz -C /usr/local/bin blogwatcher-cli && rm /tmp/bw.tgz
ENV BLOGWATCHER_DB=/home/hermes/shared/career/blogwatcher/blogwatcher-cli.db

# `requests` for the sandbox's own Python (/usr/local/bin/python3.13; Debian's python3-requests would not be seen).
# Workers write `import requests` by reflex and failed with ModuleNotFoundError. Pinned wheels + sha256 (PyPI, 2026-12-06).
RUN printf '%s\n' \
      'requests==2.34.2 --hash=sha256:2a0d60c172f83ac6ab31e4554906c0f3b3588d37b5cb939b1c061f4907e278e0' \
      'urllib3==2.8.0 --hash=sha256:0cf3cae568d36aa9576b28dfb35f11328f1cb974ca7647d9475ebb86c75ac6e3' \
      'idna==3.21 --hash=sha256:387ab0bbea1ee7a196ea5b24eb007bad0242cc3127fe96713939942bc9e720d7' \
      'certifi==2026.11.20 --hash=sha256:7422df25243767b9877031a2248cb14d09ddac9beee846f4cef3d5c9191d488f' \
      'charset-normalizer==3.5.3 --hash=sha256:96e268b0cbda016ac519513294fcd17032264085b600abaac58b93049477e132' \
      > /tmp/req.txt \
    && python3 -m pip install --no-cache-dir --require-hashes --only-binary=:all: --root-user-action=ignore -r /tmp/req.txt \
    && rm /tmp/req.txt

# careerdb CLI (copied from this repo's tools/careerdb at build time)
COPY careerdb/ /opt/careerdb/
RUN ln -sf /opt/careerdb/careerdb /usr/local/bin/careerdb
ENV CAREERDB_DIR=/home/hermes/shared/career/db

# Private file modes. docker exec starts shells with umask 0000 and Hermes does not reset it, so files the agent
# wrote were world-writable (0666). BASH_ENV covers the per-command `bash -c`; profile.d covers the `bash -l`
# session bootstrap.
RUN printf 'umask 077\n' > /etc/hermes-umask.sh && chmod 644 /etc/hermes-umask.sh \
    && mkdir -p /etc/profile.d && ln -sf /etc/hermes-umask.sh /etc/profile.d/00-hermes-umask.sh
ENV BASH_ENV=/etc/hermes-umask.sh
