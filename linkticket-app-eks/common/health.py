"""Kubernetes Probe · ALB 헬스체크 엔드포인트.

MIDDLEWARE 맨 앞에 두어 다음보다 먼저 응답한다.
- SecurityMiddleware의 HTTPS 리다이렉트 (Probe는 평문 HTTP → 301이면 ALB 헬스체크 실패)
- CommonMiddleware의 ALLOWED_HOSTS 검사 (Probe·ALB의 Host 헤더는 파드 IP → 400)

/health : liveness. 프로세스가 요청을 처리할 수 있으면 200 (외부 의존성 확인 안 함 → DB 장애로 파드가 재시작 루프에 빠지지 않게)
/ready  : readiness·ALB. DB 연결 + (booking 역할이면) Redis PING 까지 확인, 실패 시 503
"""
import logging

from django.conf import settings
from django.db import connection
from django.http import JsonResponse

logger = logging.getLogger(__name__)

LIVENESS_PATHS = ("/health", "/healthz")
READINESS_PATHS = ("/ready", "/readyz")


def _error_label(exc):
    """로그용 오류 표시: 클래스 이름 + DB 오류 코드(숫자)만. 메시지 본문은 호스트·계정명이 섞일 수 있어 남기지 않는다.

    예) OperationalError(1045) = 계정·비밀번호 불일치, (1049) = DB 없음, (2003) = 접속 불가(네트워크·SG),
        (3159) = TLS 필수인데 평문 접속, (1226) = MAX_USER_CONNECTIONS 초과
    """
    code = exc.args[0] if exc.args and isinstance(exc.args[0], int) else None
    return f"{exc.__class__.__name__}({code})" if code is not None else exc.__class__.__name__


def _check_db():
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()


def _check_redis():
    from common.redis_client import redis_client

    redis_client.ping()


class HealthCheckMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path_info.rstrip("/") or "/"
        if path in LIVENESS_PATHS:
            return JsonResponse({"status": "ok", "role": getattr(settings, "LINKTICKET_ROLE", "all")})
        if path in READINESS_PATHS:
            return self._ready()
        return self.get_response(request)

    def _ready(self):
        role = getattr(settings, "LINKTICKET_ROLE", "all")
        checks = {}
        healthy = True

        try:
            _check_db()
            checks["db"] = "ok"
        except Exception as exc:  # noqa: BLE001 - 어떤 DB 오류든 not ready
            logger.warning("readiness db check failed: %s", _error_label(exc))
            checks["db"] = "fail"
            healthy = False

        if role == "booking":
            try:
                _check_redis()
                checks["redis"] = "ok"
            except Exception as exc:  # noqa: BLE001
                logger.warning("readiness redis check failed: %s", _error_label(exc))
                checks["redis"] = "fail"
                healthy = False

        return JsonResponse({"status": "ok" if healthy else "fail", "role": role, "checks": checks},
                            status=200 if healthy else 503)
