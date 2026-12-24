FROM public.ecr.aws/docker/library/python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
ARG BUILD_VERSION=6.1.24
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
CMD ["python", "-m", "energymanager", "--addon", "--ingress", "--port", "8099", "--data", "/data/energymanager-v4.sqlite3"]
