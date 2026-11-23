FROM wolframresearch/wolframengine:15.0

USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-pip \
    && pip3 install --break-system-packages wolframclient \
    && rm -rf /var/lib/apt/lists/*
COPY server.py /opt/minerva/server.py
USER 999:999
EXPOSE 8088
ENTRYPOINT ["python3", "/opt/minerva/server.py"]
