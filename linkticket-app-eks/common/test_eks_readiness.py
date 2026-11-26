"""3차(EKS) 전환 검증 테스트: 헬스체크, 클라이언트 IP, 좌석 선점 원자성, 예매·결제 멱등성, 확정 좌석 UNIQUE.

실행: python manage.py test common.test_eks_readiness --settings=config.settings_schema_tests
Redis는 fakeredis(Lua 지원)로 대체한다. 실제 MariaDB + Redis에서의 100건 동시 요청은 loadtest/k6 스크립트로 검증한다.
"""
import threading
from datetime import date, time, timedelta
from unittest import mock

import fakeredis
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from catalog import services as catalog_services
from catalog.models import Performance, PerformanceSchedule, Seat, SeatStatus
from common import redis_keys as rk
from common.client_ip import get_client_ip
from common.exceptions import SeatAlreadyReserved
from payments import services as payment_services
from payments.models import Payment
from reservations import services as reservation_services
from reservations.models import Reservation, ReservationSeat, ReservationStatus


def make_schedule(seat_count=3):
    performance = Performance.objects.create(
        performance_name="EKS 테스트 공연", venue_name="HALL", address="Seoul", base_price=1000,
        total_seats=seat_count, performance_status="PUBLISHED", genre="CONCERT",
    )
    now = timezone.now()
    schedule = PerformanceSchedule.objects.create(
        performance=performance, performance_date=date.today() + timedelta(days=7), start_time=time(19),
        end_time=time(21), sale_status="OPEN", sale_start_at=now - timedelta(hours=1),
        sale_end_at=now + timedelta(days=6),
    )
    seats = [Seat.objects.create(schedule=schedule, seat_number=f"A-{n}", seat_grade="VIP", seat_price=1000)
             for n in range(1, seat_count + 1)]
    return schedule, seats


def make_member(name):
    return get_user_model().objects.create_user(name, f"{name}@test.invalid", password=None)


class FakeRedisMixin:
    """catalog.services 가 쓰는 redis_client 를 테스트마다 새 fakeredis로 바꾼다."""

    def setUp(self):
        super().setUp()
        self.redis = fakeredis.FakeRedis(decode_responses=True)
        patcher = mock.patch.object(catalog_services, "redis_client", self.redis)
        patcher.start()
        self.addCleanup(patcher.stop)


# ---------------------------------------------------------------------------
# 헬스체크
# ---------------------------------------------------------------------------
@override_settings(SECURE_SSL_REDIRECT=True, ALLOWED_HOSTS=["ticket.example.com"])
class HealthCheckTests(TestCase):
    def test_liveness_ignores_host_header_and_ssl_redirect(self):
        # kubelet·ALB 는 평문 HTTP + Host=파드IP 로 호출한다. 301/400 이 아니라 200 이어야 한다.
        response = self.client.get("/health", HTTP_HOST="10.0.16.25:8000")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

    def test_readiness_checks_db(self):
        response = self.client.get("/ready", HTTP_HOST="10.0.16.25:8000")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["checks"]["db"], "ok")

    @override_settings(LINKTICKET_ROLE="booking")
    def test_booking_readiness_fails_when_redis_down(self):
        with mock.patch("common.health._check_redis", side_effect=ConnectionError("down")):
            response = self.client.get("/ready", HTTP_HOST="10.0.16.25:8000")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["checks"], {"db": "ok", "redis": "fail"})

    def test_main_readiness_does_not_touch_redis(self):
        with mock.patch("common.health._check_redis", side_effect=AssertionError("main must not ping redis")):
            response = self.client.get("/ready", HTTP_HOST="10.0.16.25:8000")
        self.assertEqual(response.status_code, 200)


# ---------------------------------------------------------------------------
# 클라이언트 IP (ALB 뒤)
# ---------------------------------------------------------------------------
class ClientIpTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    @override_settings(NUM_PROXIES=1)
    def test_uses_rightmost_hop_added_by_alb(self):
        # 클라이언트가 앞쪽에 위조 값을 넣어도 ALB가 덧붙인 맨 뒤 값만 신뢰한다
        request = self.factory.get("/", HTTP_X_FORWARDED_FOR="6.6.6.6, 203.0.113.7", REMOTE_ADDR="10.0.1.10")
        self.assertEqual(get_client_ip(request), "203.0.113.7")

    @override_settings(NUM_PROXIES=0)
    def test_direct_connection_uses_remote_addr(self):
        request = self.factory.get("/", HTTP_X_FORWARDED_FOR="6.6.6.6", REMOTE_ADDR="192.0.2.1")
        self.assertEqual(get_client_ip(request), "192.0.2.1")

    @override_settings(NUM_PROXIES=1)
    def test_missing_header_falls_back_to_remote_addr(self):
        request = self.factory.get("/", REMOTE_ADDR="192.0.2.1")
        self.assertEqual(get_client_ip(request), "192.0.2.1")


# ---------------------------------------------------------------------------
# Redis 좌석 선점 원자성
# ---------------------------------------------------------------------------
class SeatHoldAtomicityTests(FakeRedisMixin, SimpleTestCase):
    def test_100_concurrent_holds_on_same_seat_have_exactly_one_winner(self):
        barrier = threading.Barrier(100)
        results = []
        lock = threading.Lock()

        def attempt(member_id):
            barrier.wait()
            won = catalog_services.try_acquire_seat_hold(member_id, schedule_id=1, seat_id=7)
            with lock:
                results.append((member_id, won))

        threads = [threading.Thread(target=attempt, args=(m,)) for m in range(1, 101)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        winners = [m for m, won in results if won]
        self.assertEqual(len(results), 100)
        self.assertEqual(len(winners), 1)
        self.assertEqual(self.redis.get(rk.seat_hold_key(1, 7)), str(winners[0]))
        self.assertGreater(self.redis.ttl(rk.seat_hold_key(1, 7)), 0)

    def test_release_only_deletes_own_hold(self):
        self.assertTrue(catalog_services.try_acquire_seat_hold(10, 1, 7))
        self.assertFalse(catalog_services.release_seat_hold(20, 1, 7))  # 다른 회원은 못 지운다
        self.assertEqual(self.redis.get(rk.seat_hold_key(1, 7)), "10")
        self.assertTrue(catalog_services.release_seat_hold(10, 1, 7))
        self.assertIsNone(self.redis.get(rk.seat_hold_key(1, 7)))

    def test_rate_limit_counter_always_gets_ttl(self):
        from common.exceptions import RateLimitExceeded

        with mock.patch.object(rk, "HOLD_RATE_LIMIT_MAX_ATTEMPTS", 3):
            for _ in range(3):
                catalog_services.check_hold_rate_limit("203.0.113.7", 1)
            with self.assertRaises(RateLimitExceeded):
                catalog_services.check_hold_rate_limit("203.0.113.7", 1)
        key = rk.hold_rate_limit_key("203.0.113.7", 1)
        self.assertEqual(self.redis.get(key), "4")
        self.assertGreater(self.redis.ttl(key), 0)


# ---------------------------------------------------------------------------
# API: 좌석 선점 · 예매 멱등성 · 결제 멱등성 · 확정 좌석 UNIQUE
# ---------------------------------------------------------------------------
class BookingApiTests(FakeRedisMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.schedule, self.seats = make_schedule()
        self.alice = make_member("alice")
        self.bob = make_member("bob")
        self.api_a = APIClient()
        self.api_a.force_login(self.alice)
        self.api_b = APIClient()
        self.api_b.force_login(self.bob)

    def hold(self, api, seat):
        return api.post(f"/api/seats/{seat.pk}/hold/")

    def test_hold_requires_login_and_existing_seat(self):
        self.assertIn(APIClient().post(f"/api/seats/{self.seats[0].pk}/hold/").status_code, (401, 403))
        self.assertEqual(self.api_a.post("/api/seats/999999/hold/").status_code, 404)

    def test_second_member_gets_409(self):
        self.assertEqual(self.hold(self.api_a, self.seats[0]).status_code, 200)
        response = self.hold(self.api_b, self.seats[0])
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error_code"], "SEAT_ALREADY_HELD")

    def test_reservation_idempotency_key_returns_same_reservation(self):
        self.hold(self.api_a, self.seats[0])
        body = {"schedule_id": self.schedule.pk, "seat_ids": [self.seats[0].pk]}
        first = self.api_a.post("/api/reservations/", body, format="json", HTTP_IDEMPOTENCY_KEY="click-1")
        second = self.api_a.post("/api/reservations/", body, format="json", HTTP_IDEMPOTENCY_KEY="click-1")
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["data"]["reservation_id"], second.json()["data"]["reservation_id"])
        self.assertEqual(Reservation.objects.filter(member=self.alice).count(), 1)

    def test_payment_is_idempotent_and_marks_active_seat(self):
        self.hold(self.api_a, self.seats[0])
        reservation = self.api_a.post("/api/reservations/",
                                      {"schedule_id": self.schedule.pk, "seat_ids": [self.seats[0].pk]},
                                      format="json").json()["data"]
        pay = {"reservation_id": reservation["reservation_id"], "payment_method": "CARD"}
        first = self.api_a.post("/api/payments/", pay, format="json")
        second = self.api_a.post("/api/payments/", pay, format="json")
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["data"]["payment_id"], second.json()["data"]["payment_id"])
        self.assertEqual(Payment.objects.count(), 1)
        rs = ReservationSeat.objects.get(reservation_id=reservation["reservation_id"])
        self.assertEqual(rs.active_seat_key, self.seats[0].pk)
        self.seats[0].refresh_from_db()
        self.assertEqual(self.seats[0].seat_status, SeatStatus.RESERVED)

    def test_second_confirmation_of_same_seat_is_rejected(self):
        # Redis 락이 유실돼 두 회원이 같은 좌석으로 결제 대기 예매를 만든 상황을 강제로 재현
        seat = self.seats[1]
        res_a = Reservation.objects.create(member=self.alice, schedule=self.schedule, reservation_code="RSV-A",
                                           total_amount=1000)
        res_b = Reservation.objects.create(member=self.bob, schedule=self.schedule, reservation_code="RSV-B",
                                           total_amount=1000)
        ReservationSeat.objects.create(reservation=res_a, seat=seat, price=1000)
        ReservationSeat.objects.create(reservation=res_b, seat=seat, price=1000)

        payment_services.confirm_payment(res_a, "CARD")
        with self.assertRaises(SeatAlreadyReserved):
            payment_services.confirm_payment(res_b, "CARD")
        res_b.refresh_from_db()
        self.assertEqual(res_b.reservation_status, ReservationStatus.PENDING_PAYMENT)
        self.assertEqual(ReservationSeat.objects.filter(active_seat_key=seat.pk).count(), 1)

    def test_active_seat_unique_is_enforced_by_database(self):
        seat = self.seats[2]
        res_a = Reservation.objects.create(member=self.alice, schedule=self.schedule, reservation_code="RSV-C",
                                           total_amount=1000)
        res_b = Reservation.objects.create(member=self.bob, schedule=self.schedule, reservation_code="RSV-D",
                                           total_amount=1000)
        ReservationSeat.objects.create(reservation=res_a, seat=seat, price=1000, active_seat_key=seat.pk)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ReservationSeat.objects.create(reservation=res_b, seat=seat, price=1000, active_seat_key=seat.pk)

    def test_cancel_releases_active_seat_for_resale(self):
        seat = self.seats[0]
        self.hold(self.api_a, seat)
        reservation = reservation_services.create_reservation(self.alice, self.schedule.pk, [seat.pk])
        payment_services.confirm_payment(reservation, "CARD")
        reservation_services.cancel_reservation(reservation, allow_seat_resale=True)
        self.assertFalse(ReservationSeat.objects.filter(active_seat_key=seat.pk).exists())
        seat.refresh_from_db()
        self.assertEqual(seat.seat_status, SeatStatus.AVAILABLE)

    def test_cancelled_reservation_cannot_be_paid(self):
        from common.exceptions import ReservationExpired

        self.hold(self.api_a, self.seats[0])
        reservation = reservation_services.create_reservation(self.alice, self.schedule.pk, [self.seats[0].pk])
        reservation_services.cancel_reservation(reservation, allow_seat_resale=True)
        with self.assertRaises(ReservationExpired):
            payment_services.confirm_payment(reservation, "CARD")


# ---------------------------------------------------------------------------
# booking 역할 URLConf
# ---------------------------------------------------------------------------
@override_settings(ROOT_URLCONF="config.urls_booking")
class BookingUrlConfTests(FakeRedisMixin, TestCase):
    def test_booking_exposes_only_booking_apis(self):
        schedule, seats = make_schedule(1)
        self.assertEqual(self.client.get(f"/api/schedules/{schedule.pk}/seats/").status_code, 200)
        self.assertEqual(self.client.get("/api/performances/").status_code, 404)
        self.assertEqual(self.client.get("/").status_code, 404)
        self.assertEqual(self.client.get("/health").status_code, 200)


# ---------------------------------------------------------------------------
# 비즈니스 메트릭
# ---------------------------------------------------------------------------
class SeatHoldMetricTests(FakeRedisMixin, TestCase):
    def value(self, result):
        from prometheus_client import REGISTRY

        return REGISTRY.get_sample_value("linkticket_seat_hold_total", {"result": result}) or 0.0

    def test_hold_results_are_counted(self):
        schedule, seats = make_schedule(1)
        a, b = APIClient(), APIClient()
        a.force_login(make_member("m1"))
        b.force_login(make_member("m2"))
        before = {r: self.value(r) for r in ("success", "conflict")}
        a.post(f"/api/seats/{seats[0].pk}/hold/")
        b.post(f"/api/seats/{seats[0].pk}/hold/")
        self.assertEqual(self.value("success") - before["success"], 1)
        self.assertEqual(self.value("conflict") - before["conflict"], 1)


# ---------------------------------------------------------------------------
# DB 초기화 명령
# ---------------------------------------------------------------------------
class BootstrapDbStatementTests(SimpleTestCase):
    def test_app_account_gets_dml_only_with_tls_and_connection_cap(self):
        from django.core.management.base import CommandError

        from catalog.management.commands.bootstrap_db import build_statements

        stmts = build_statements("ticket_app", "ticketing_db", 200, True)
        sqls = [sql for sql, _ in stmts]
        self.assertIn("REQUIRE SSL WITH MAX_USER_CONNECTIONS 200", sqls[1])
        self.assertEqual(sqls[2], "GRANT SELECT, INSERT, UPDATE, DELETE ON `ticketing_db`.* TO 'ticket_app'@'%'")
        self.assertTrue(all("%%" in sql for sql, needs_pw in stmts if needs_pw))  # 드라이버 %-포맷 대비
        with self.assertRaises(CommandError):
            build_statements("x'; DROP USER root; --", "ticketing_db", 200, True)


# ---------------------------------------------------------------------------
# 라우팅 일치 (팀 합의 2번): Django 역할 분리 ↔ ALB Ingress ↔ 로컬 nginx 가 같은 경로를 booking으로 보내는지
# ---------------------------------------------------------------------------
class RoutingConsistencyTests(SimpleTestCase):
    BOOKING_URLS = {
        "schedule-seat-list": {"schedule_id": 1},
        "seat-hold": {"seat_id": 1},
        "reservation-create": {},
        "reservation-list-mine": {},
        "reservation-detail": {"reservation_id": 1},
        "reservation-cancel": {"reservation_id": 1},
        "payment-create": {},
        "payment-refund": {"payment_id": 1},
    }
    MAIN_URLS = [
        "/", "/booking/", "/media/poster.webp", "/api/performances/", "/api/performances/1/schedules/",
        "/api/admin/reservations/", "/api/staff/schedules/1/seats/", "/api/notices/",
    ]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from pathlib import Path

        import yaml
        from django.conf import settings
        from django.urls import reverse

        base = Path(settings.BASE_DIR)
        values = yaml.safe_load((base / "helm/linkticket/values.yaml").read_text(encoding="utf-8"))
        cls.ingress_paths = [(p["path"], p["pathType"]) for p in values["ingress"]["bookingPaths"]]
        main = values["ingress"]["mainPath"]
        # AWS LBC 규칙 순서: Exact → Prefix(경로 긴 순) → ImplementationSpecific(매니페스트 순). 먼저 맞는 규칙이 이긴다.
        rules = [(p, t, "booking") for p, t in cls.ingress_paths] + [(main["path"], main["pathType"], "main")]
        order = {"Exact": 0, "Prefix": 1, "ImplementationSpecific": 2}
        exact = [r for r in rules if r[1] == "Exact"]
        prefix = sorted([r for r in rules if r[1] == "Prefix"], key=lambda r: -len(r[0]))
        impl = [r for r in rules if r[1] == "ImplementationSpecific"]
        cls.alb_rules = exact + prefix + impl
        assert all(r[1] in order for r in rules)
        cls.nginx = (base / "deploy/local/nginx.conf").read_text(encoding="utf-8")
        cls.booking_urls = [reverse(name, kwargs=kw, urlconf="config.urls") for name, kw in cls.BOOKING_URLS.items()]

    @staticmethod
    def _alb_match(url, path, path_type):
        import re

        if path_type == "Exact":
            return url == path
        if path_type == "Prefix":
            return path == "/" or url == path or url.startswith(path.rstrip("/") + "/")
        return re.fullmatch(re.escape(path).replace(r"\*", ".*"), url) is not None

    def alb_backend(self, url):
        for path, path_type, backend in self.alb_rules:
            if self._alb_match(url, path, path_type):
                return backend
        return None

    def test_alb_rule_order_sends_booking_urls_to_booking(self):
        for url in self.booking_urls:
            with self.subTest(url=url):
                self.assertEqual(self.alb_backend(url), "booking")

    def test_alb_rule_order_sends_other_urls_to_main(self):
        for url in self.MAIN_URLS:
            with self.subTest(url=url):
                self.assertEqual(self.alb_backend(url), "main")

    def alb_routes_to_booking(self, url):
        import re

        for path, path_type in self.ingress_paths:
            if path_type == "Prefix" and (url == path or url.startswith(path.rstrip("/") + "/")):
                return True
            if path_type == "ImplementationSpecific" and re.fullmatch(re.escape(path).replace(r"\*", ".*"), url):
                return True
        return False

    def nginx_routes_to_booking(self, url):
        import re

        regexes, prefixes = [], []
        for match in re.finditer(r"location\s+(~\s+)?(\S+)\s*\{[^}]*proxy_pass\s+http://(\w+)", self.nginx):
            (regexes if match.group(1) else prefixes).append((match.group(2), match.group(3)))
        for pattern, upstream in regexes:  # nginx: 정규식 location이 접두어보다 우선
            if re.search(pattern, url):
                return upstream == "booking_service"
        best = max((p for p in prefixes if url.startswith(p[0])), key=lambda p: len(p[0]))
        return best[1] == "booking_service"

    def test_route_names_match_split(self):
        from config.url_split import BOOKING_ROUTE_NAMES

        self.assertEqual(set(self.BOOKING_URLS), set(BOOKING_ROUTE_NAMES))

    def test_ingress_values_match_rule_table(self):
        from config.url_split import BOOKING_PATH_RULES

        kinds = {"wildcard": "ImplementationSpecific", "prefix": "Prefix"}
        self.assertEqual(self.ingress_paths, [(p, kinds[k]) for p, k in BOOKING_PATH_RULES])

    def test_every_booking_api_goes_to_booking_everywhere(self):
        from django.urls import Resolver404, get_resolver

        booking, main = get_resolver("config.urls_booking"), get_resolver("config.urls_main")
        for url in self.booking_urls:
            with self.subTest(url=url):
                self.assertTrue(self.alb_routes_to_booking(url), "ALB Ingress")
                self.assertTrue(self.nginx_routes_to_booking(url), "local nginx")
                booking.resolve(url)
                with self.assertRaises(Resolver404):
                    main.resolve(url)

    def test_other_paths_go_to_main_everywhere(self):
        from django.urls import Resolver404, get_resolver

        booking, main = get_resolver("config.urls_booking"), get_resolver("config.urls_main")
        for url in self.MAIN_URLS:
            with self.subTest(url=url):
                self.assertFalse(self.alb_routes_to_booking(url), "ALB Ingress")
                self.assertFalse(self.nginx_routes_to_booking(url), "local nginx")
                main.resolve(url)
                with self.assertRaises(Resolver404):
                    booking.resolve(url)


class ReadinessErrorLabelTest(SimpleTestCase):
    def test_db_error_code_is_logged_without_message(self):
        from common.health import _error_label

        class OperationalError(Exception):
            pass

        label = _error_label(OperationalError(1045, "Access denied for user 'ticket_app'@'10.0.16.5'"))
        self.assertEqual(label, "OperationalError(1045)")
        self.assertNotIn("ticket_app", label)

    def test_error_without_code(self):
        from common.health import _error_label

        self.assertEqual(_error_label(TimeoutError("x")), "TimeoutError")
