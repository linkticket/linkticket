"""booking-service 전용 URLConf (LINKTICKET_ROLE=booking).

config/url_split.py 의 BOOKING_ROUTE_NAMES 에 있는 API만 노출한다.
경로는 2차와 동일(프론트엔드 수정 없음). 그 외 경로가 booking으로 오면 404.
헬스체크(/health, /ready)는 HealthCheckMiddleware가 처리한다.
"""
from config import urls as full_urls
from config.url_split import BOOKING_ROUTE_NAMES, filter_urlpatterns

urlpatterns = filter_urlpatterns(full_urls.urlpatterns, lambda name: name in BOOKING_ROUTE_NAMES)
