"""
참조: 개발 기능 명세서 v2.0 5.1절(좌석 임시 선점), 6.4절(레이트리밋)

이 파일의 함수 시그니처는 다른 개발자/AI가 그대로 사용해야 하는 계약이다.
별도 "네이밍 컨벤션 규칙" 문서의 함수 시그니처 계약표를 함께 참고한다.
"""
from django.db.models import Count

from common import redis_keys as rk
from common.exceptions import RateLimitExceeded, SeatAlreadyHeld, SeatAlreadyReserved
from common.redis_client import redis_client

from .models import Performance, PerformanceStatus, Seat, SeatStatus


# 3차: 2차의 GET→DELETE, INCR→EXPIRE 2단계 호출을 Lua 스크립트 1회로 바꿔 원자적으로 처리한다.
#  - 해제: GET과 DELETE 사이에 TTL이 만료되고 다른 회원이 같은 좌석을 잡으면, 그 회원의 락을 지워 버리는 경쟁 조건 제거
#  - 레이트리밋: INCR 직후 프로세스가 죽으면 TTL 없는 키가 남아 해당 IP가 영구 차단되는 문제 제거
# Redis는 Lua 스크립트를 단일 명령처럼 원자적으로 실행한다.
_RELEASE_IF_OWNER_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""

_INCR_WITH_TTL_LUA = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return count
"""


def check_hold_rate_limit(client_ip: str, schedule_id: int) -> None:
    """6.4절: IP당 1분 좌석 선점 시도 횟수 제한 (INCR + 최초 1회 EXPIRE를 원자적으로)."""
    key = rk.hold_rate_limit_key(client_ip=client_ip, schedule_id=schedule_id)
    count = int(redis_client.eval(_INCR_WITH_TTL_LUA, 1, key, rk.HOLD_RATE_LIMIT_TTL_SECONDS))
    if count > rk.HOLD_RATE_LIMIT_MAX_ATTEMPTS:
        raise RateLimitExceeded()


def try_acquire_seat_hold(member_id: int, schedule_id: int, seat_id: int) -> bool:
    """좌석 선점 락 획득 시도. SET NX EX 단일 명령이므로 동시에 몇 건이 와도 정확히 1건만 True.
    값으로 member_id를 저장해 이후 해제·예매 생성 시 소유자를 검증한다."""
    key = rk.seat_hold_key(schedule_id, seat_id)
    return bool(redis_client.set(key, str(member_id), nx=True, ex=rk.SEAT_HOLD_TTL_SECONDS))


def hold_seat(member_id: int, schedule_id: int, seat_id: int, client_ip: str) -> None:
    """5.1절: Redis SET NX EX 300으로 좌석 임시 선점."""
    check_hold_rate_limit(client_ip, schedule_id)

    seat = Seat.objects.get(pk=seat_id, schedule_id=schedule_id)
    if seat.seat_status != SeatStatus.AVAILABLE:
        raise SeatAlreadyReserved()

    if not try_acquire_seat_hold(member_id, schedule_id, seat_id):
        raise SeatAlreadyHeld()


def release_seat_hold(member_id: int, schedule_id: int, seat_id: int) -> bool:
    """5.1절: 선점 해제 (DELETE /api/seats/{id}/hold/). 내 락일 때만 삭제(원자적). 삭제했으면 True."""
    key = rk.seat_hold_key(schedule_id, seat_id)
    return bool(redis_client.eval(_RELEASE_IF_OWNER_LUA, 1, key, str(member_id)))


def is_seat_held_by(member_id: int, schedule_id: int, seat_id: int) -> bool:
    """4장: 예매 생성 시 이 좌석이 실제로 해당 회원에 의해 선점되어 있는지 확인."""
    key = rk.seat_hold_key(schedule_id, seat_id)
    held_by = redis_client.get(key)
    return held_by is not None and int(held_by) == member_id


def get_schedule_seat_stats(schedule_id: int) -> dict:
    """8장 관리자 대시보드: 회차별 좌석 상태 집계.
    반환: {"AVAILABLE": n, "RESERVED": n, "BLOCKED": n, "total": n}"""
    stats = {status: 0 for status in SeatStatus.values}
    rows = Seat.objects.filter(schedule_id=schedule_id).values("seat_status").annotate(count=Count("seat_id"))
    for row in rows:
        stats[row["seat_status"]] = row["count"]
    stats["total"] = sum(stats.values())
    return stats


def count_published_performances() -> int:
    """8장 대시보드: 현재 공개(PUBLISHED) 상태인 공연 수."""
    return Performance.objects.filter(performance_status=PerformanceStatus.PUBLISHED).count()


def get_total_unsold_seats() -> int:
    """8장 대시보드: 전체 공연 기준 미판매(AVAILABLE) 좌석 수."""
    return Seat.objects.filter(seat_status=SeatStatus.AVAILABLE).count()
