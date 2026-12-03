FROM wolframresearch/wolframengine:15.0

USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-pip \
    && rm -rf /var/lib/apt/lists/*

COPY backend/pyproject.toml /opt/minerva/backend/pyproject.toml
COPY backend/src /opt/minerva/backend/src
COPY backend/registry /opt/minerva/backend/registry
RUN pip3 install --break-system-packages --no-cache-dir /opt/minerva/backend

USER 999:999
EXPOSE 8080
ENTRYPOINT ["python3", "-m", "uvicorn", "minerva.api:app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
