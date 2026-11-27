# The trainer, for a PC of the home (HOUSE-94, D-54, D-59): the study of the notebooks, in the background.
# Built from the repository root: docker build -f deploy/trainer/Dockerfile -t housemind-trainer .
# It is never part of the add-on: the home server forecasts, the PC studies.
FROM python:3.14-slim
RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
# Optuna and Evidently (with pandas) only here; NVIDIA's libraries are removed as in the services image
RUN pip install --no-cache-dir ".[trainer]" \
    && pip freeze | grep "^nvidia-" | cut -d= -f1 | xargs -r pip uninstall -y \
    && python -m pip uninstall -y pip \
    && rm -rf /usr/local/lib/python3*/ensurepip
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin housemind \
    && mkdir -p /state && chown housemind /state
USER housemind
# the token, the data of a study in progress and the reports stay in /state; no usage statistics leave the PC
ENV HOUSEMIND_TRAINER_STATE=/state \
    DO_NOT_TRACK=1 \
    PYTHONUNBUFFERED=1
VOLUME /state
ENTRYPOINT ["python", "-m", "housemind.trainer"]
CMD ["--daemon"]
