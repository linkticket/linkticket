"""main-service 전용 URLConf (LINKTICKET_ROLE=main).

전체 URL에서 booking API(config/url_split.py BOOKING_ROUTE_NAMES)만 뺀 것.
ALB가 booking 경로를 main으로 잘못 보내더라도 main은 Redis를 건드리지 않고 404를 돌려준다
(세션은 DB 저장으로 합의되어 main 파드는 Redis 접근 권한 자체가 없다 - 계획서 6.3절 2번).
"""
from config import urls as full_urls
from config.url_split import BOOKING_ROUTE_NAMES, filter_urlpatterns

urlpatterns = filter_urlpatterns(full_urls.urlpatterns, lambda name: name not in BOOKING_ROUTE_NAMES)
