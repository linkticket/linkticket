"""
main 읽기 API·화면 데이터 마이크로 캐시 (12/02 5,000 VU 부하 테스트 후속)

배경: 12/02 부하에서 요청의 약 75%가 main(/, 공연 목록, 회차 목록)으로 갔고 main이
HPA 최대(10)에 도달했다. DB는 연결 25%·CPU 38%로 여유였으므로 병목은 main CPU다.
이 응답들은 사용자와 무관하고 몇 초 늦어도 되는 데이터라, 같은 결과를 반복 계산하지
않도록 짧게 캐시한다.

- 설정: MICROCACHE_SECONDS (settings_eks 기본 5, 환경 변수로 조정, 0이면 끔). 로컬·테스트 기본 0
- 저장소: 기본 캐시(LocMemCache, 파드·워커 프로세스별 메모리). 인프라 변경 없음
- 범위: 공연 목록·상세·회차 목록 API, 홈/공연 목록 화면이 쓰는 목록 데이터
- 제외: 좌석 목록·선점·예매·결제 (정합성 직결, booking)
- 무효화: 공연·회차·공지를 저장/삭제하면 같은 프로세스의 캐시는 즉시 무효화(세대 번호 증가).
  다른 파드·워커는 최대 MICROCACHE_SECONDS 뒤에 반영된다.
- cache_page를 쓰지 않는 이유: 세션 인증으로 Vary: Cookie가 붙어 로그인 사용자마다
  캐시가 쪼개진다. 응답 데이터만 캐시하고, 봉투는 EnvelopeMixin이 그대로 씌운다.
"""
from django.conf import settings
from django.core.cache import cache
from rest_framework.response import Response

KEY_PREFIX = "microcache:"
_GENERATION_KEY = KEY_PREFIX + "generation"


def _ttl():
    return int(getattr(settings, "MICROCACHE_SECONDS", 0))


def _key(kind, name):
    generation = cache.get_or_set(_GENERATION_KEY, 0, None)
    return f"{KEY_PREFIX}{generation}:{kind}:{name}"


def invalidate(*args, **kwargs):
    """시그널 수신용. 세대 번호를 올려 이전 키를 모두 무효로 만든다(해당 프로세스 한정)."""
    try:
        cache.incr(_GENERATION_KEY)
    except ValueError:
        cache.set(_GENERATION_KEY, 1, None)


class MicroCacheMixin:
    """GET 응답 데이터(봉투 씌우기 전)를 전체 경로(쿼리 포함) 기준으로 짧게 캐시한다.

    사용법: EnvelopeMixin 뒤, generics.*APIView 앞에 둔다.
        class FooListView(EnvelopeMixin, MicroCacheMixin, generics.ListAPIView): ...
    """

    def get(self, request, *args, **kwargs):
        ttl = _ttl()
        if ttl <= 0:
            return super().get(request, *args, **kwargs)
        key = _key("api", request.get_full_path())
        data = cache.get(key)
        if data is not None:
            return Response(data)
        response = super().get(request, *args, **kwargs)
        if response.status_code == 200:
            cache.set(key, response.data, ttl)
        return response


def cached(name, compute):
    """화면용 목록 데이터처럼 인자 없는 계산 결과를 짧게 캐시한다."""
    ttl = _ttl()
    if ttl <= 0:
        return compute()
    return cache.get_or_set(_key("ui", name), compute, ttl)


def connect_invalidation():
    """CatalogConfig.ready()에서 호출: 공연·회차·공지 변경 시 캐시 무효화."""
    from django.apps import apps
    from django.db.models.signals import post_delete, post_save

    for label in ("catalog.Performance", "catalog.PerformanceSchedule", "notices.Notice"):
        model = apps.get_model(label)
        post_save.connect(invalidate, sender=model, dispatch_uid=f"microcache-save-{label}")
        post_delete.connect(invalidate, sender=model, dispatch_uid=f"microcache-delete-{label}")
