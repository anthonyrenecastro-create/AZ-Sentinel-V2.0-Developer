# AZ Sentinel V2.0 Developer — gateway image (multi-stage).
#
# The Rust extension is compiled in a rust toolchain stage and installed
# as a wheel into the runtime image. The previous single-stage build ran
# `maturin develop` inside python:slim, which fails: no rustc in the image
# (CI caught this). Do not put the extension build back into the runtime
# stage without a Rust toolchain.

# ── Stage 1: compile the extension (release profile only) ──
# Base is python:3.12-bookworm (same Debian/glibc as the runtime slim
# image, and the same CPython the wheel must target) with rustup on top.
FROM python:3.12-bookworm AS rustbuild

ENV CARGO_TERM_COLOR=always

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    pkg-config \
    && rm -rf /var/lib/apt/lists/* \
    && curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
ENV PATH="/root/.cargo/bin:${PATH}"

RUN python -m pip install maturin

WORKDIR /build
COPY rust /build/rust
# maturin build (not develop): produces a wheel installable with pip,
# and does not require an active virtualenv the way `develop` does.
RUN cd /build/rust && maturin build --release --out /build/wheels

# ── Stage 2: runtime ──
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements-dev.txt /app/requirements-dev.txt
RUN python -m pip install --upgrade pip && python -m pip install -r /app/requirements-dev.txt \
    && python -m pip install "psycopg[binary]>=3.2"

COPY --from=rustbuild /build/wheels /wheels
RUN python -m pip install /wheels/az_sentinel_core-*.whl

COPY gateway /app/gateway
COPY migrations /app/migrations
COPY README.md /app/README.md

EXPOSE 8000
CMD ["uvicorn", "gateway.main:app", "--host", "0.0.0.0", "--port", "8000"]
