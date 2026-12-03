FROM python:3.13-alpine

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PIP_NO_CACHE_DIR=1
ENV PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN apk update \
    && apk upgrade --no-cache \
    && rm -rf /var/cache/apk/*

COPY requirements.txt .

RUN python -m pip install \
    --no-cache-dir \
    --no-compile \
    -r requirements.txt \
    && python -m pip uninstall -y pip

COPY --chown=10001:10001 controller.py .

USER 10001:10001

CMD ["python", "controller.py"]
