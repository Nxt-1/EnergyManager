FROM ghcr.io/nxt-1/energymanager-python@sha256:e123d49d13f666b842ae2b925bf30703910481c67c89edc0a6b42e09d2b2168d
ARG BUILD_VERSION=6.2.21
ARG BUILD_ARCH=amd64
LABEL io.hass.version="${BUILD_VERSION}" \
      io.hass.type="app" \
      io.hass.arch="${BUILD_ARCH}" \
      org.opencontainers.image.source="https://github.com/Nxt-1/EnergyManager" \
      org.opencontainers.image.description="EnergyManager 6 joint EV, ESS and appliance planning and control"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml /app/pyproject.toml
COPY src /app/src
COPY requirements.lock /app/requirements.lock
RUN pip install --no-cache-dir -r requirements.lock \
    && pip install --no-cache-dir --no-deps . \
    && pip check \
    && test "$(python -I -m energymanager --version)" = "EnergyManager ${BUILD_VERSION}"
CMD ["python", "-m", "energymanager", "--addon", "--ingress", "--port", "8099", "--data", "/data"]
