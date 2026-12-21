# AthuriumBox hub image. Contains only this repository's hub code: no data, no keys, no config.
# Built from source; the build context is the repository root (see docker-compose.yaml). Base pinned
# by digest; refresh it for security patches:
# docker buildx imagetools inspect python:3.12-slim-bookworm
FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

# uid AND gid 10001: pinned so the data volume keeps its owner across rebuilds.
RUN groupadd --system --gid 10001 athrbox \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin athrbox \
 && mkdir /data && chown athrbox:athrbox /data

WORKDIR /app
COPY hub/ /app/hub/
# Runtime dependencies of the hub besides hub/: the price table (probe/pricing.py, pricing.json,
# imported by hub/page.py; all of probe/ is copied) and the front end web/, which hub/page.py
# bundles from <repo root>/web into the single inlined page that / serves.
COPY probe/ /app/probe/
COPY web/ /app/web/
COPY scripts/verify_public.py /app/scripts/verify_public.py
COPY schema/public_fields.json /app/schema/public_fields.json
COPY deploy/entrypoint.sh /usr/local/bin/athrBOX-entrypoint
RUN chmod 0755 /usr/local/bin/athrBOX-entrypoint

USER 10001:10001
VOLUME /data
ENTRYPOINT ["athrBOX-entrypoint"]
