# Cat Studio -- Home Assistant app image.
#
# Base pinned literally, same as dynasty_advisor: since Supervisor 2026.04.0
# BUILD_FROM is only passed when a build file exists.
FROM ghcr.io/home-assistant/base-python:3.13-alpine3.24-2026.06.1

ARG BUILD_VERSION="0.2.0"
ARG BUILD_ARCH="amd64"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

# Standard library only, plus Pillow: Gemini returns PNG, Instagram takes JPEG,
# and the page wants small thumbnails.
RUN pip install --no-cache-dir "pillow>=11,<13"

COPY studio /app/studio
COPY rootfs /

LABEL \
    io.hass.type="app" \
    io.hass.name="Cat Studio" \
    io.hass.description="Daily posts of your cat from your own photos, approved in Home Assistant and posted on a schedule." \
    io.hass.url="https://github.com/ilituchy/ha-automations/tree/main/cat_studio" \
    io.hass.version="${BUILD_VERSION}" \
    io.hass.arch="${BUILD_ARCH}" \
    org.opencontainers.image.title="Cat Studio" \
    org.opencontainers.image.source="https://github.com/ilituchy/ha-automations" \
    org.opencontainers.image.licenses="MIT" \
    org.opencontainers.image.version="${BUILD_VERSION}"

EXPOSE 8099
