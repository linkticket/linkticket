# syntax=docker/dockerfile:1.7
# LINKTICKET 3차 앱 이미지 (main / booking 공용, LINKTICKET_ROLE로 역할 선택)
# - 멀티스테이지: 빌드 도구·pip 캐시를 런타임 이미지에 남기지 않는다
# - slim 베이스 + Non-root(UID 10001) : Kyverno 정책(Non-root) 충족, distroless 전환은 P2
# - 정적 파일은 빌드 시 collectstatic → WhiteNoise가 서빙 (Nginx 불필요)
# - RDS CA 번들 포함 → DB_SSL_CA=/etc/ssl/rds/global-bundle.pem
#
# 빌드:  docker build -t linkticket-app:$(git rev-parse --short HEAD) .

ARG PYTHON_VERSION=3.12

FROM python:${PYTHON_VERSION}-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements.txt requirements-eks.txt ./
RUN pip install --prefix=/install -r requirements-eks.txt


FROM python:${PYTHON_VERSION}-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=config.settings_eks \
    STATIC_ROOT=/app/staticfiles \
    MEDIA_ROOT=/app/media \
    DB_SSL_CA=/etc/ssl/rds/global-bundle.pem \
    PROMETHEUS_MULTIPROC_DIR=/tmp/prometheus \
    METRICS_PORT=9102 \
    PORT=8000

# ca-certificates: ElastiCache(rediss://) 서버 인증서 검증용 시스템 CA
# apt-get upgrade: 베이스 이미지 이후 나온 Debian 보안 패치 반영 (Trivy OS 취약점 대응)
RUN apt-get update \
 && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app

# RDS 전 리전 CA 번들 (AWS 공식 배포 경로)
# ADD --chmod는 암묵적으로 만든 상위 디렉터리(/etc/ssl/rds)에도 644를 적용해 실행(x) 비트가 빠진다.
# 그러면 non-root(10001)가 디렉터리를 통과하지 못해 stat에서 PermissionError → 디렉터리를 먼저 755로 만든다.
# (로컬 compose는 DB_SSL_CA를 비워 이 경로를 쓰지 않아 EKS 첫 배포에서 발견됨: 트러블슈팅 18)
RUN install -d -m 0755 /etc/ssl/rds
ADD --chmod=644 https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem /etc/ssl/rds/global-bundle.pem
RUN chmod 0755 /etc/ssl/rds

COPY --from=build /install /usr/local

# 런타임에는 pip가 필요 없다 → 제거해 공격 표면과 Trivy 탐지 대상을 줄인다
RUN python -m pip uninstall -y pip setuptools wheel 2>/dev/null || true

WORKDIR /app
COPY --chown=app:app . .

# 이미지 빌드 단계에서는 DB·시크릿 없이 정적 파일만 수집한다 (settings_eks의 LINKTICKET_BUILD 분기)
RUN LINKTICKET_BUILD=1 python manage.py collectstatic --noinput \
 && mkdir -p /app/media \
 && chown -R app:app /app/staticfiles /app/media

USER 10001:10001
# 회귀 방지: 앱 사용자로 CA 번들을 읽을 수 없으면 이미지 빌드 자체를 실패시킨다
RUN test -r /etc/ssl/rds/global-bundle.pem && head -c 27 /etc/ssl/rds/global-bundle.pem | grep -q "BEGIN CERTIFICATE"
# 8000: 앱(ALB 대상) / 9102: Prometheus 메트릭(클러스터 내부 전용)
EXPOSE 8000 9102

CMD ["gunicorn", "-c", "deploy/gunicorn.eks.conf.py", "config.wsgi:application"]
