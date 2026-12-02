# ---- Stage 1: Build React + Vite Web Console ----
FROM --platform=$BUILDPLATFORM node:22-alpine AS webui-build

WORKDIR /webui
COPY webui/package.json webui/package-lock.json ./
RUN npm ci
COPY webui/ ./
# vite.config.ts outputs to ../module/static/app -> /module/static/app
RUN npm run build


# ---- Stage 2: Build Python dependencies & fetch rclone ----
FROM python:3.11.9-alpine AS py-build

WORKDIR /app
RUN apk add --no-cache --virtual .build-deps gcc musl-dev
COPY requirements.txt /app/
RUN pip install --no-cache-dir \
    --trusted-host pypi.org \
    --trusted-host files.pythonhosted.org \
    --trusted-host pypi.python.org \
    -r requirements.txt
RUN apk add --no-cache rclone


# ---- Stage 3: Minimal Production Runtime ----
FROM python:3.11.9-alpine AS runtime

ENV PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

WORKDIR /app
RUN apk add --no-cache tzdata ffmpeg 7zip

# Python dependencies & rclone binary
COPY --from=py-build /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=py-build /usr/bin/rclone /app/rclone/rclone

# Application Python code (without webui source / node_modules)
COPY media_downloader.py /app/
COPY module /app/module
COPY utils /app/utils

# Built React SPA bundle
COPY --from=webui-build /module/static/app /app/module/static/app

EXPOSE 5000
CMD ["python", "media_downloader.py"]
