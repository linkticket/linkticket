# 부하 테스트 후 정합성 점검 (계획서 6.2: 중복 예매 0건 / 잔류 락 0건)
# 실행: kubectl cp 로 파드 /tmp 에 복사 → python manage.py shell -c "exec(open('/tmp/cc.py', encoding='utf-8-sig').read())"
# 조회만 한다. DB·Redis를 바꾸지 않는다.
#
# 주의: seed_loadtest --reset-seats 는 좌석을 AVAILABLE로 되돌리고 active_seat_id를 비우지만
#       이전 회차의 CONFIRMED 예매 행은 지우지 않는다. 그래서 회차를 거듭하면 같은 좌석의 CONFIRMED가
#       "여러 회차에 걸쳐" 쌓인다(테스트 데이터 재사용, 결함 아님).
#       초과 판매 판정은 "같은 판매 회차 안에서" 같은 좌석이 두 번 확정됐는지로 본다.
#       → 회차는 예매 요청의 Idempotency-Key(k6 스크립트가 실행 ID를 넣음)로 구분한다.
from collections import defaultdict
from django.db.models import Count
from catalog.models import Seat, SeatStatus
from reservations.models import ReservationSeat, ReservationStatus
from common.redis_client import redis_client


def ts_of(key):
    """멱등성 키에서 실행 시각(ms)을 꺼낸다.
    k6-<RUN_ID>-<vu> (booking_flow rush) / race-<RUN_ID>-<vu> (confirm_race) / smoke-<ts> (smoke)
    RUN_ID는 k6가 VU마다 init을 다시 실행해서 VU별로 수 ms씩 다르다 → 아래에서 가까운 값끼리 한 회차로 묶는다."""
    if not key:
        return None
    parts = key.split("-")
    if parts[0] in ("k6", "race", "smoke") and len(parts) >= 2 and parts[1].isdigit():
        return int(parts[1])
    return None


GAP_MS = 10_000  # 한 실행의 VU init은 수십 ms 안에 끝난다. 10초 넘게 벌어지면 다른 실행으로 본다


print("== DB")
rows = (ReservationSeat.objects
        .filter(reservation__reservation_status=ReservationStatus.CONFIRMED)
        .values_list("seat_id", "reservation__schedule_id", "reservation__idempotency_key"))
rows = list(rows)
stamps = sorted({ts_of(k) for _, _, k in rows if ts_of(k) is not None})
run_start = {}
current = None
for t in stamps:
    if current is None or t - prev > GAP_MS:
        current = t
    run_start[t] = current
    prev = t

by_run_seat = defaultdict(int)
by_seat = defaultdict(set)
unknown = 0
for seat_id, schedule_id, key in rows:
    t = ts_of(key)
    if t is None:
        unknown += 1
        continue
    run = run_start[t]
    by_run_seat[(run, schedule_id, seat_id)] += 1
    by_seat[(schedule_id, seat_id)].add(run)

total_confirmed = len(rows)
same_run_dup = [k for k, n in by_run_seat.items() if n > 1]          # 같은 회차 안 중복 확정 = 초과 판매
cross_run = sum(1 for runs in by_seat.values() if len(runs) > 1)      # 리셋 후 다른 회차에서 다시 팔림 = 정상
runs = sorted({k[0] for k in by_run_seat})
run_sizes = {r: sum(n for (rr, _, _), n in by_run_seat.items() if rr == r) for r in runs}

per_schedule = (ReservationSeat.objects
                .filter(reservation__reservation_status=ReservationStatus.CONFIRMED)
                .values("reservation__schedule_id").annotate(n=Count("reservation_seat_id"))
                .order_by("reservation__schedule_id"))
print("확정 예매 좌석(누적):", total_confirmed, {r["reservation__schedule_id"]: r["n"] for r in per_schedule})
print("테스트 회차:", len(runs), "회차별 확정 수:", list(run_sizes.values()), "/ 회차 불명 확정:", unknown)
print("리셋 후 재판매된 좌석(회차 간, 정상):", cross_run)
print("같은 회차 안 중복 확정(초과 판매, 0이어야 함):", len(same_run_dup), same_run_dup[:5])

# 현재 회차 기준: 확정 좌석 키(active_seat_id, UNIQUE)와 좌석 상태가 서로 맞는지
active = ReservationSeat.objects.filter(active_seat_key__isnull=False).count()
reserved = Seat.objects.filter(seat_status=SeatStatus.RESERVED).count()
print("현재 회차 active_seat_id 채워진 행:", active, "/ RESERVED 좌석:", reserved, "(같아야 함)")

print("== Redis")
# TTL(기본 300초)이 지나면 0이어야 한다. TTL이 없는 키(-1)는 유실 락 = 결함
holds = list(redis_client.scan_iter(match="seat_hold:*", count=1000))
no_ttl = [k for k in holds if redis_client.ttl(k) == -1]
print("남아 있는 선점 키:", len(holds), "/ TTL 없는 키:", len(no_ttl))
if holds:
    print("가장 긴 남은 TTL(초):", max(redis_client.ttl(k) for k in holds))
