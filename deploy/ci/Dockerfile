# CI image of the maintainers' own gate chain for scripts/test-server.sh; not needed to build or run Lumen Server. The image
# names below belong to a private registry that is not public yet. Built from the repository root; the toolchains are
# the pinned ones of the release images.
#   docker build -f deploy/ci/Dockerfile -t git.example.com/lumen/server-ci:<date> .
#   docker push git.example.com/lumen/server-ci:<date>      # then pin the digest in the gate workflow
FROM rust:1.100.0-slim-bookworm@sha256:bb875b0f8ce726053e259034848c471840e96bfe591fd52556178ae9a05e6126 AS rust
# cargo-audit: the RustSec check of the lock files (the advisory database is fetched at run time).
RUN rustup component add rustfmt clippy \
 && cargo install --locked --version 0.23.0 cargo-audit && rm -rf /usr/local/cargo/registry

FROM golang:1.27.4-bookworm@sha256:b754301872c53d3dff666ec39e3fae971dc6f5ecd5a9b01fdefabbebb0f59901 AS go
FROM node:24.22.3-bookworm@sha256:6b33b0be1647d1a577f9cebb6c8fc2587cc02c98c9956af8d0289df1791a3d10 AS node
FROM docker:29-cli@sha256:34507eb5069d8be82c95dd3b6987d4250fd5fee49b82e2509b7d7a7030740d6d AS docker
FROM postgres:18.7-bookworm@sha256:1757c628698dd1ca67ff7a5fc386bfd91040afc62a45484c346c788b0cbe5402 AS postgres

# Camera RAW: LibRaw's own programs, built as in deploy/Dockerfile.rust.
FROM python:3.14.10-slim-bookworm@sha256:e60ad028afdcdd14772a3d46decf0eaf616720f9102aeb4397a2045ff6718c3d AS libraw-build
RUN apt-get update && apt-get install -y --no-install-recommends g++ make pkg-config zlib1g-dev libjpeg62-turbo-dev && rm -rf /var/lib/apt/lists/*
COPY licenses/photo-formats/libraw/LibRaw-0.22.1.tar.gz /tmp/
RUN echo "a789dc4e2409e2901d93793a4e0b80c7b49d0d97cf6ad71c850eb7616acfd786  /tmp/LibRaw-0.22.1.tar.gz" | sha256sum -c && \
    tar -xzf /tmp/LibRaw-0.22.1.tar.gz -C /tmp && cd /tmp/LibRaw-0.22.1 && \
    ./configure --disable-shared --disable-lcms --disable-jasper --disable-openmp && \
    make -j 4 bin/dcraw_emu bin/raw-identify && strip bin/dcraw_emu bin/raw-identify

FROM python:3.14.10-slim-bookworm@sha256:e60ad028afdcdd14772a3d46decf0eaf616720f9102aeb4397a2045ff6718c3d
# PostgreSQL 18 from PGDG with the postgres image's key: the server the job starts for the gate (without
# the package's default cluster) and pg_dump/pg_restore of the backup tests. en_US.UTF-8 is the locale
# of the postgres image's databases. libgs-common: Ghostscript's ICC profiles, which tests/test_photo_formats.py
# reads at /usr/share/ghostscript/iccprofiles (Debian keeps them in /usr/share/color/icc/ghostscript).
COPY --from=postgres /usr/local/share/keyrings/postgres.gpg.asc /usr/local/share/keyrings/
COPY --from=postgres /etc/apt/sources.list.d/pgdg.list /etc/apt/sources.list.d/
RUN mkdir -p /etc/postgresql-common/createcluster.d \
 && echo 'create_main_cluster = false' > /etc/postgresql-common/createcluster.d/ci.conf \
 && apt-get update && apt-get install -y --no-install-recommends \
      gcc libc6-dev ca-certificates git openssh-client openssh-server ffmpeg imagemagick libjxl-tools \
      libavif-bin tesseract-ocr tesseract-ocr-deu tesseract-ocr-eng poppler-utils libseccomp2 openssl \
      locales postgresql-18 fonts-liberation2 fonts-dejavu-core fonts-noto-core libgs-common \
 && rm -rf /var/lib/apt/lists/* && mkdir /run/sshd \
 && mkdir -p /usr/share/ghostscript && ln -s /usr/share/color/icc/ghostscript /usr/share/ghostscript/iccprofiles \
 && localedef -i en_US -c -f UTF-8 -A /usr/share/locale/locale.alias en_US.UTF-8
COPY --from=libraw-build /tmp/LibRaw-0.22.1/bin/dcraw_emu /tmp/LibRaw-0.22.1/bin/raw-identify /usr/bin/
COPY --from=rust /usr/local/rustup /usr/local/rustup
COPY --from=rust /usr/local/cargo /usr/local/cargo
COPY --from=go /usr/local/go /usr/local/go
# node: the gate's JavaScript contract tests and the runner's JavaScript actions; npm: npm audit.
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
# The tests only render compose files (docker compose config); the job has no Docker daemon.
COPY --from=docker /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker /usr/local/libexec/docker/cli-plugins/docker-compose /usr/local/libexec/docker/cli-plugins/docker-compose
COPY requirements-dev.txt requirements-test.lock /tmp/requirements/
# Test fixtures start their helper programs with #!/usr/bin/python3.
RUN pip install --no-cache-dir -r /tmp/requirements/requirements-dev.txt && rm -r /tmp/requirements \
 && ln -s /usr/local/bin/python3 /usr/bin/python3 && ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm
# The job runs as root (the runner copies the checkout in as root); the gate runs as the unprivileged
# user lumen, which owns CARGO_HOME for the registry downloads.
RUN useradd -m -u 1000 lumen && chown -R lumen: /usr/local/cargo
ENV RUSTUP_HOME=/usr/local/rustup CARGO_HOME=/usr/local/cargo GOTOOLCHAIN=local \
    PATH=/usr/local/cargo/bin:/usr/local/go/bin:$PATH
