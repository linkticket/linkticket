"""LINKTICKET 3차 EKS 컨테이너 설정.

settings_aws.py(2차 EC2)와의 차이
- NFS/EFS 마운트 강제 제거: 정적 파일은 WhiteNoise로 이미지에 포함, 미디어는 MEDIA_ROOT(볼륨)
- DB TLS: RDS가 require_secure_transport=1 이므로 DB_SSL_CA(RDS CA 번들)로 접속
- Redis: ElastiCache TLS(rediss://) + AUTH. booking 역할만 Redis를 사용
- 세션 저장소를 SESSION_BACKEND로 선택(db 기본 / redis) - 팀 합의 전까지 토글로 유지
- LINKTICKET_ROLE(main | booking | all)로 URLConf 분리: 같은 이미지, 두 Deployment
- 헬스체크(/health, /ready)는 HealthCheckMiddleware가 ALLOWED_HOSTS·SSL 리다이렉트보다 먼저 처리

환경 변수는 deploy/local/app.env.example 참고.
"""
import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

# 이미지 빌드 단계(collectstatic)에서는 DB·시크릿 없이 import 되어야 한다.
BUILD_PHASE = os.environ.get("LINKTICKET_BUILD") == "1"
if BUILD_PHASE:
    os.environ.setdefault("DB_ENGINE", "sqlite")

from .settings import *  # noqa: E402,F401,F403
from .settings import MIDDLEWARE as _BASE_MIDDLEWARE  # noqa: E402


def env_bool(name, default):
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def env_list(name, default=""):
    return [v.strip() for v in os.environ.get(name, default).split(",") if v.strip()]


def required(name):
    value = os.environ.get(name, "").strip()
    if not value and not BUILD_PHASE:
        raise ImproperlyConfigured(f"Missing environment variable: {name}")
    return value


# ---------------------------------------------------------------------------
# 서비스 역할 (같은 이미지를 main / booking 두 Deployment로 띄운다)
# ---------------------------------------------------------------------------
LINKTICKET_ROLE = os.environ.get("LINKTICKET_ROLE", "all").strip().lower()
if LINKTICKET_ROLE not in ("main", "booking", "all"):
    raise ImproperlyConfigured("LINKTICKET_ROLE must be one of main, booking, all")

ROOT_URLCONF = {"booking": "config.urls_booking", "main": "config.urls_main"}.get(LINKTICKET_ROLE, "config.urls")

# ---------------------------------------------------------------------------
# 기본 보안
# ---------------------------------------------------------------------------
DEBUG = False

SECRET_KEY = required("DJANGO_SECRET_KEY") or "build-only-not-a-secret-key-0123456789abcdefghijklmnopqrstuvwxyz"
if not BUILD_PHASE and (len(SECRET_KEY) < 50 or SECRET_KEY.startswith(("dev-", "build-only"))):
    raise ImproperlyConfigured("Use a randomly generated DJANGO_SECRET_KEY (50+ chars)")

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS")
if not BUILD_PHASE and (not ALLOWED_HOSTS or "*" in ALLOWED_HOSTS):
    raise ImproperlyConfigured("DJANGO_ALLOWED_HOSTS must list explicit hosts (no wildcard)")

CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS")

# ALB가 TLS를 종료하고 X-Forwarded-Proto를 붙인다. 로컬 compose는 SECURE_SSL_REDIRECT=False
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", True)
SESSION_COOKIE_SECURE = env_bool("SECURE_COOKIES", True)
CSRF_COOKIE_SECURE = env_bool("SECURE_COOKIES", True)
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_HSTS_SECONDS = int(os.environ.get("SECURE_HSTS_SECONDS", "0"))

# 클라이언트 IP 판별에 신뢰할 프록시 수 (EKS: ALB 1단 = 1, 로컬 nginx 1단 = 1, 직접 접속 = 0)
NUM_PROXIES = int(os.environ.get("NUM_PROXIES", "1"))

# ---------------------------------------------------------------------------
# DB (RDS MariaDB 10.11, TLS 필수)
# ---------------------------------------------------------------------------
if not BUILD_PHASE:
    if DATABASES["default"]["ENGINE"] != "django.db.backends.mysql":  # noqa: F405
        raise ImproperlyConfigured("EKS settings require MariaDB/MySQL (DB_ENGINE=mysql)")

    db = DATABASES["default"]  # noqa: F405
    # Django는 MySQL용 커넥션 풀이 없다. gunicorn worker 1개 = 영속 연결 1개.
    # 파드당 DB 연결 수 = GUNICORN_WORKERS (계획서 6.2절 Connection 산정 기준)
    db["CONN_MAX_AGE"] = int(os.environ.get("DB_CONN_MAX_AGE", "60"))
    db["CONN_HEALTH_CHECKS"] = True
    db["OPTIONS"]["connect_timeout"] = int(os.environ.get("DB_CONNECT_TIMEOUT", "5"))

    db_ssl_ca = os.environ.get("DB_SSL_CA", "").strip()
    if db_ssl_ca:
        if not Path(db_ssl_ca).is_file():
            raise ImproperlyConfigured(f"DB_SSL_CA file not found: {db_ssl_ca}")
        db["OPTIONS"]["ssl"] = {"ca": db_ssl_ca}
    elif env_bool("DB_SSL_REQUIRED", True):
        raise ImproperlyConfigured("DB_SSL_CA is required (RDS enforces TLS). Set DB_SSL_REQUIRED=False only for local compose")

# ---------------------------------------------------------------------------
# Redis (booking 좌석 선점 락 전용). main은 SESSION_BACKEND=db 이면 Redis를 쓰지 않는다
# ---------------------------------------------------------------------------
REDIS_URL = os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0")
if LINKTICKET_ROLE == "booking" and not BUILD_PHASE:
    required("REDIS_URL")

# ---------------------------------------------------------------------------
# 세션: db (팀 합의 1번 확정) | redis(2차 방식, 되돌릴 때만)
#   db    : main·booking이 같은 DB 세션 테이블을 읽는다 → main 파드는 Redis 불필요(6.3절 2번 성립)
#   redis : 2차와 동일(cached_db). main도 Redis가 필요하므로 6.3절 2번 정책과 충돌
# ---------------------------------------------------------------------------
SESSION_BACKEND = os.environ.get("SESSION_BACKEND", "db").strip().lower()
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
# main 읽기 API·화면 목록 마이크로 캐시 초 (common/microcache.py). 0이면 끔
MICROCACHE_SECONDS = int(os.environ.get("MICROCACHE_SECONDS", "5"))

if SESSION_BACKEND == "redis":
    from urllib.parse import urlsplit, urlunsplit

    _redis = urlsplit(REDIS_URL)
    CACHES["sessions"] = {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": urlunsplit(_redis._replace(path="/" + os.environ.get("SESSION_REDIS_DB", "0"), query="")),
        "KEY_PREFIX": "linkticket:sessions",
        "OPTIONS": {"socket_connect_timeout": 5, "socket_timeout": 5},
    }
    SESSION_ENGINE = "django.contrib.sessions.backends.cached_db"
    SESSION_CACHE_ALIAS = "sessions"
elif SESSION_BACKEND == "db":
    SESSION_ENGINE = "django.contrib.sessions.backends.db"
else:
    raise ImproperlyConfigured("SESSION_BACKEND must be db or redis")

# ---------------------------------------------------------------------------
# 정적 파일(WhiteNoise, 이미지에 포함) / 미디어(볼륨)
# ---------------------------------------------------------------------------
STATIC_ROOT = Path(os.environ.get("STATIC_ROOT", "/app/staticfiles"))
MEDIA_ROOT = Path(os.environ.get("MEDIA_ROOT", "/app/media"))
MEDIA_URL = "/media/"

NFT_UPLOADS_ENABLED = False
NFT_MEDIA_ROOT = None
NFT_NFS_MOUNT = None
COLLECTIBLE_LINKS_ENABLED = False

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

MIDDLEWARE = list(_BASE_MIDDLEWARE)
if "whitenoise.middleware.WhiteNoiseMiddleware" not in MIDDLEWARE:
    MIDDLEWARE.insert(MIDDLEWARE.index("django.middleware.security.SecurityMiddleware") + 1,
                      "whitenoise.middleware.WhiteNoiseMiddleware")

# ---------------------------------------------------------------------------
# Prometheus (django-prometheus): HTTP 요청 수·지연·상태 코드, DB 쿼리 수
#   노출은 앱 URL이 아니라 gunicorn master의 9102/TCP (deploy/gunicorn.eks.conf.py)
#   헬스체크는 HealthCheckMiddleware가 먼저 응답하므로 요청 지표에 섞이지 않는다
# ---------------------------------------------------------------------------
METRICS_ENABLED = env_bool("METRICS_ENABLED", True)
if METRICS_ENABLED:
    INSTALLED_APPS = [*INSTALLED_APPS, "django_prometheus"]  # noqa: F405
    MIDDLEWARE.insert(1, "django_prometheus.middleware.PrometheusBeforeMiddleware")  # HealthCheck 바로 뒤
    MIDDLEWARE.append("django_prometheus.middleware.PrometheusAfterMiddleware")
    if not BUILD_PHASE:
        DATABASES["default"]["ENGINE"] = "django_prometheus.db.backends.mysql"  # noqa: F405
    PROMETHEUS_EXPORT_MIGRATIONS = False
    # 멀티프로세스 디렉터리는 gunicorn(on_starting)이 만든다. gunicorn 없이 실행되는 관리 명령
    # (migrate·seed_loadtest 등)은 DB 쿼리 지표를 기록하다 디렉터리가 없어 FileNotFoundError로 죽으므로 미리 만든다.
    _prom_dir = os.environ.get("PROMETHEUS_MULTIPROC_DIR", "").strip()
    if _prom_dir and not BUILD_PHASE:
        os.makedirs(_prom_dir, exist_ok=True)

# ---------------------------------------------------------------------------
# 로그: 컨테이너 stdout (Loki가 수집)
# ---------------------------------------------------------------------------
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "plain": {"format": "%(asctime)s %(levelname)s %(name)s role=" + LINKTICKET_ROLE + " %(message)s"},
    },
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL", "INFO")},
    "loggers": {
        "django.security.DisallowedHost": {"handlers": ["console"], "level": "WARNING", "propagate": False},
    },
}
