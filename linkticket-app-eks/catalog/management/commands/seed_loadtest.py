"""부하·정합성 테스트용 데이터와 로그인 세션을 만든다.

    python manage.py seed_loadtest --members 100 --seats 100 --output loadtest/out/sessions.json

만드는 것
- 공연 1건(LOADTEST), 판매 중(OPEN) 회차 1건, 좌석 N석
- 테스트 회원 M명(loadtest001 ...). 비밀번호는 사용 불가 상태(로그인 불가)로 만든다.
- 회원마다 세션을 직접 발급해 sessionid를 JSON으로 저장한다.
  k6가 로그인 API를 부르지 않아도 되므로, 비밀번호 해싱(PBKDF2) CPU 부하가 측정 결과를 왜곡하지 않는다.

여러 번 실행해도 같은 공연·회원을 재사용한다. --reset-seats 로 좌석 상태와 Redis 선점 키를 초기화한다.
출력 파일에는 유효한 세션 ID가 들어 있으므로 커밋하지 말고 테스트 후 삭제한다.
"""
import json
from datetime import date, time, timedelta
from importlib import import_module
from pathlib import Path

from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY, get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from catalog.models import (
    Performance,
    PerformanceGenre,
    PerformanceSchedule,
    PerformanceStatus,
    SaleStatus,
    Seat,
    SeatStatus,
)

LOADTEST_PERFORMANCE_NAME = "LOADTEST 티켓 오픈 시뮬레이션"


class Command(BaseCommand):
    help = "Create load-test performance, seats, members and pre-issued login sessions"

    def add_arguments(self, parser):
        parser.add_argument("--members", type=int, default=100)
        parser.add_argument("--seats", type=int, default=100)
        parser.add_argument("--output", default="loadtest/out/sessions.json")
        parser.add_argument("--session-hours", type=int, default=12)
        parser.add_argument("--reset-seats", action="store_true",
                            help="좌석을 AVAILABLE로, 예매 확정 표시와 Redis 선점 키를 초기화")

    def handle(self, *args, **opts):
        with transaction.atomic():
            schedule = self._performance_and_schedule(opts["seats"])
            seat_ids = list(Seat.objects.filter(schedule=schedule).order_by("pk").values_list("pk", flat=True))
            members = self._members(opts["members"])

        if opts["reset_seats"]:
            self._reset(schedule, seat_ids)

        sessions = [self._issue_session(m, opts["session_hours"]) for m in members]

        output = Path(opts["output"])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps({
            "schedule_id": schedule.pk,
            "seat_ids": seat_ids,
            "sessions": sessions,
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        self.stdout.write(self.style.SUCCESS(
            f"schedule_id={schedule.pk} seats={len(seat_ids)} members={len(sessions)} -> {output}"
        ))

    def _performance_and_schedule(self, seat_count):
        performance, _ = Performance.objects.get_or_create(
            performance_name=LOADTEST_PERFORMANCE_NAME,
            defaults=dict(
                description="k6 부하·정합성 테스트 전용 데이터",
                venue_name="LOADTEST HALL",
                address="Seoul",
                base_price=100000,
                total_seats=seat_count,
                performance_status=PerformanceStatus.PUBLISHED,
                genre=PerformanceGenre.CONCERT,
            ),
        )
        now = timezone.now()
        schedule, _ = PerformanceSchedule.objects.get_or_create(
            performance=performance,
            performance_date=date.today() + timedelta(days=30),
            start_time=time(19, 0),
            defaults=dict(
                end_time=time(21, 0),
                sale_status=SaleStatus.OPEN,
                sale_start_at=now - timedelta(hours=1),
                sale_end_at=now + timedelta(days=29),
            ),
        )
        existing = Seat.objects.filter(schedule=schedule).count()
        Seat.objects.bulk_create([
            Seat(schedule=schedule, seat_number=f"A-{n}", seat_grade="VIP", seat_price=100000)
            for n in range(existing + 1, seat_count + 1)
        ])
        return schedule

    def _members(self, count):
        Member = get_user_model()
        members = []
        for n in range(1, count + 1):
            username = f"loadtest{n:03d}"
            member = Member.objects.filter(username=username).first()
            if member is None:
                # password=None → set_unusable_password: 이 계정으로는 로그인할 수 없다
                member = Member.objects.create_user(username, f"{username}@loadtest.invalid", password=None,
                                                    first_name=f"부하테스트{n:03d}")
            members.append(member)
        return members

    def _issue_session(self, member, hours):
        store = import_module(settings.SESSION_ENGINE).SessionStore()
        store[SESSION_KEY] = str(member.pk)
        store[BACKEND_SESSION_KEY] = settings.AUTHENTICATION_BACKENDS[0]
        store[HASH_SESSION_KEY] = member.get_session_auth_hash()
        store.set_expiry(hours * 3600)
        store.create()
        return {"member_id": member.pk, "username": member.username, "sessionid": store.session_key}

    def _reset(self, schedule, seat_ids):
        from common import redis_keys as rk
        from common.redis_client import redis_client
        from reservations.models import ReservationSeat

        Seat.objects.filter(pk__in=seat_ids).update(seat_status=SeatStatus.AVAILABLE)
        ReservationSeat.objects.filter(seat_id__in=seat_ids).update(active_seat_key=None)
        keys = [rk.seat_hold_key(schedule.pk, seat_id) for seat_id in seat_ids]
        deleted = 0
        for i in range(0, len(keys), 500):
            deleted += redis_client.delete(*keys[i:i + 500])
        for key in redis_client.scan_iter(match=f"rate:hold:*:{schedule.pk}", count=500):
            redis_client.delete(key)
        self.stdout.write(f"reset: seats AVAILABLE, {deleted} hold keys removed")
