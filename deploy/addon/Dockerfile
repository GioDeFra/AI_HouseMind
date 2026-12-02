# The add-on's image: Mosquitto and the five services, started by housemind.addon (HOUSE-124).
# Built from the repository root, one per architecture:
#   docker build -f deploy/addon/Dockerfile --build-arg BUILD_ARCH=amd64 .
FROM python:3.14-slim
ARG BUILD_ARCH=amd64
ARG BUILD_VERSION=dev
LABEL io.hass.type="addon" io.hass.name="HouseMind" io.hass.arch="${BUILD_ARCH}" io.hass.version="${BUILD_VERSION}"
# security fixes of the base system published after the base image was built, and the MQTT broker
RUN apt-get update && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends mosquitto \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
# as in deploy/Dockerfile: no GPU libraries, and no pip once the services are installed
RUN pip install --no-cache-dir . \
    && pip freeze | grep "^nvidia-" | cut -d= -f1 | xargs -r pip uninstall -y \
    && python -m pip uninstall -y pip \
    && rm -rf /usr/local/lib/python3*/ensurepip
COPY deploy/mosquitto/acl /etc/housemind/acl
# what the control page writes into the one file for a PC of the home (HOUSE-142, web/pc_file.py)
COPY deploy/trainer.compose.yaml /etc/housemind/deploy/
COPY deploy/monitoring /etc/housemind/deploy/monitoring
RUN chown root:mosquitto /etc/housemind/acl && chmod 0640 /etc/housemind/acl
# the launcher runs as root to prepare /data; each service then runs as this user, the broker as its own
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin housemind
CMD ["python", "-m", "housemind.addon"]
