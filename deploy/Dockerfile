# One image for the five services; compose picks the service with the command.
# Built from the repository root: docker build -f deploy/Dockerfile .
FROM python:3.14-slim
# security fixes of the base system published after the base image was built
RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
# xgboost pulls in NVIDIA's NCCL for multi-GPU training; a home server forecasts on its CPU only. pip itself
# is removed last: it carries its own copies of libraries with known vulnerabilities and is not needed to run.
RUN pip install --no-cache-dir . \
    && pip freeze | grep "^nvidia-" | cut -d= -f1 | xargs -r pip uninstall -y \
    && python -m pip uninstall -y pip \
    && rm -rf /usr/local/lib/python3*/ensurepip
COPY houses ./houses
# the sources of the one file for a PC of the home, written by the control page (HOUSE-142)
COPY deploy/trainer.compose.yaml /etc/housemind/deploy/
COPY deploy/monitoring /etc/housemind/deploy/monitoring
# the services never run as root: a service that is taken over cannot touch the rest of the system
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin housemind \
    && mkdir -p /data /run/housemind/testhome && chown housemind /data /run/housemind/testhome
USER housemind
ENV HOUSE_CONFIG=/app/houses/example.yaml \
    HOUSEMIND_DATA=/data
VOLUME /data
