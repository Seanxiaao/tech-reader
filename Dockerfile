# One image, two containers: `reader serve` and `reader worker` (see infra/compose.yaml).
FROM --platform=$BUILDPLATFORM node:24-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 READER_DATA_DIR=/data
# The code finds ../../config and ../../web/dist relative to itself, so keep the repo's layout.
WORKDIR /app/backend
COPY backend/pyproject.toml ./
COPY backend/reader ./reader
RUN pip install --no-cache-dir -e .
COPY config /app/config
COPY --from=web /web/dist /app/web/dist
RUN useradd --uid 1000 --no-create-home reader && mkdir /data && chown reader /data
USER reader
CMD ["reader", "serve", "--host", "0.0.0.0"]
