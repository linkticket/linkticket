"""main-service / booking-service URL 분리의 단일 기준.

booking으로 보낼 API를 **라우트 이름**으로 여기 한 곳에만 정의한다.
- config/urls_booking.py : 이 이름들만 남긴 URLConf
- config/urls_main.py    : 이 이름들을 뺀 URLConf (main으로 booking 요청이 잘못 와도 Redis를 건드리지 않고 404)
- ALB Ingress(helm/linkticket/values.yaml ingress.bookingPaths)와 로컬 nginx(deploy/local/nginx.conf)는
  아래 BOOKING_PATH_PREFIXES 와 같은 경로를 booking으로 보낸다.
  세 곳이 어긋나면 common/test_eks_readiness.py 의 라우팅 일치 테스트가 실패한다.

팀 합의(2번): 계획서의 /api/booking/* 대신 현재 코드의 실제 API 경로를 그대로 쓴다(프론트엔드 수정 없음).
"""
from django.urls import URLPattern, URLResolver

# booking-service가 처리하는 API (티켓 오픈 시 부하가 몰리는 경로)
BOOKING_ROUTE_NAMES = frozenset({
    "schedule-seat-list",     # GET    /api/schedules/<id>/seats/          좌석 현황 (오픈 직후 폴링)
    "seat-hold",              # POST/DELETE /api/seats/<id>/hold/        좌석 선점 (Redis 락)
    "reservation-create",     # POST   /api/reservations/
    "reservation-list-mine",  # GET    /api/reservations/mine/
    "reservation-detail",     # GET    /api/reservations/<id>/
    "reservation-cancel",     # POST   /api/reservations/<id>/cancel/
    "payment-create",         # POST   /api/payments/
    "payment-refund",         # POST   /api/payments/<id>/refund/
})

# ALB·nginx 경로 규칙 (사람이 읽는 기준표. Ingress values와 nginx.conf가 이 표를 따른다)
#   ("/api/schedules/*/seats/", "wildcard")  ALB ImplementationSpecific (* = 한 경로 구간)
#   ("/api/seats", "prefix") ...             ALB Prefix
BOOKING_PATH_RULES = (
    ("/api/schedules/*/seats/", "wildcard"),
    ("/api/seats", "prefix"),
    ("/api/reservations", "prefix"),
    ("/api/payments", "prefix"),
)


def filter_urlpatterns(patterns, keep):
    """URLConf 트리에서 keep(route_name)이 True인 패턴만 남긴 새 리스트를 만든다."""
    result = []
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            children = filter_urlpatterns(pattern.url_patterns, keep)
            if children:
                result.append(URLResolver(pattern.pattern, children, pattern.default_kwargs,
                                          pattern.app_name, pattern.namespace))
        elif isinstance(pattern, URLPattern) and keep(pattern.name):
            result.append(pattern)
    return result
