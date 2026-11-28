# FreshSWE sandbox image: the competition's Dockerfile.public plus every task's pinned environment, offline.
# Build from the release root:  docker build -t freshswe-sandbox:latest -f docker/Dockerfile .
FROM python:3.13-slim

RUN apt-get update -qq \
    && apt-get install -y -qq --no-install-recommends git patch protobuf-compiler pigz \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir pytest pytest-timeout==2.1.0 typer pdm-backend setuptools wheel poetry-core hatchling \
       flit-core editables hatch-vcs setuptools-scm \
    && mkdir -p /wheels

RUN git config --global user.email "agent@eval" \
    && git config --global user.name "Agent" \
    && git config --global init.defaultBranch main

ENV TEST_TMPDIR=/tmp \
    SETUPTOOLS_SCM_PRETEND_VERSION=99.0.0

# Pinned per-task environments, installed by sandbox/setup.py from this offline wheelhouse.
COPY wheelhouse/ /opt/freshswe/wheelhouse/
COPY locks/ /opt/freshswe/locks/

# Build backends the projects declare, so offline editable installs (--no-build-isolation) work.
RUN pip install --no-cache-dir --no-index --find-links /opt/freshswe/wheelhouse \
      hatch-vcs hatch-fancy-pypi-readme setuptools-scm uv-build || true

WORKDIR /workspace
