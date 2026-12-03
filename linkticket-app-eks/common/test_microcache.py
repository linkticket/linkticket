"""
main 마이크로 캐시 검증 (common/microcache.py)
- 공연 목록·회차 목록 API: 5초 안의 두 번째 요청은 DB를 다시 조회하지 않는다
- 좌석 목록(booking): 캐시하지 않는다 → 매번 DB 조회 (정합성)
- 응답 모양(봉투)은 그대로다
- 화면용 목록 데이터(catalog_rows, notice_rows): 두 번째 호출은 DB 조회 0
- 공연·공지를 저장하면 같은 프로세스 캐시는 즉시 무효화
- MICROCACHE_SECONDS=0(로컬·테스트 기본)이면 캐시하지 않음
- catalog_rows N+1 제거: 공연 수와 관계없이 쿼리 2번, 가장 빠른 회차 날짜는 그대로
"""
from datetime import date, time, timedelta

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from catalog.models import Performance, PerformanceSchedule

from common import ui_views


@override_settings(MICROCACHE_SECONDS=5)
class MicroCacheApiTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_performance_list_second_request_hits_cache(self):
        first = self.client.get("/api/performances/")
        self.assertEqual(first.status_code, 200)
        with self.assertNumQueries(0):
            second = self.client.get("/api/performances/")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json(), second.json())
        self.assertEqual(second.json()["success"], True)

    def test_query_string_is_part_of_cache_key(self):
        self.client.get("/api/performances/?status=PUBLISHED")
        with self.assertNumQueries(1):
            self.client.get("/api/performances/?status=DRAFT")

    def test_schedule_list_second_request_hits_cache(self):
        self.client.get("/api/performances/1/schedules/")
        with self.assertNumQueries(0):
            response = self.client.get("/api/performances/1/schedules/")
        self.assertEqual(response.status_code, 200)

    def test_seat_list_is_not_cached(self):
        self.client.get("/api/schedules/1/seats/")
        with self.assertNumQueries(1):
            self.client.get("/api/schedules/1/seats/")

    def test_not_found_is_not_cached(self):
        self.assertEqual(self.client.get("/api/performances/999999/").status_code, 404)
        with self.assertNumQueries(1):
            self.client.get("/api/performances/999999/")


@override_settings(MICROCACHE_SECONDS=5)
class MicroCacheUiTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_catalog_rows_second_call_hits_cache(self):
        first = ui_views.catalog_rows()
        with self.assertNumQueries(0):
            second = ui_views.catalog_rows()
        self.assertEqual(first, second)

    def test_notice_rows_second_call_hits_cache(self):
        ui_views.notice_rows()
        with self.assertNumQueries(0):
            ui_views.notice_rows()


class CatalogRowsQueryTests(TestCase):
    def setUp(self):
        cache.clear()
        now = timezone.now()
        for i in range(5):
            p = Performance.objects.create(
                performance_name=f"공연 {i}", venue_name="HALL", address="서울 강남구", base_price=1000,
                total_seats=10, performance_status="PUBLISHED", genre="CONCERT",
            )
            for d in (20, 5, 12):   # 일부러 날짜 순서를 섞어 넣는다
                PerformanceSchedule.objects.create(
                    performance=p, performance_date=date(2027, 1, d), start_time=time(19), end_time=time(21),
                    sale_start_at=now, sale_end_at=now + timedelta(days=30),
                )

    def test_no_n_plus_one(self):
        with self.assertNumQueries(2):   # 공연 1번 + 회차 prefetch 1번 (공연 5개여도)
            rows, demo = ui_views._catalog_rows()
        self.assertFalse(demo)
        self.assertEqual(len(rows), 5)

    def test_earliest_schedule_date_unchanged(self):
        rows, _ = ui_views._catalog_rows()
        self.assertTrue(all(r["date"] == "2027-01-05" for r in rows))


@override_settings(MICROCACHE_SECONDS=5)
class MicroCacheInvalidationTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_saving_performance_invalidates(self):
        self.client.get("/api/performances/")
        Performance.objects.create(
            performance_name="새 공연", venue_name="HALL", address="서울", base_price=1000,
            total_seats=10, performance_status="PUBLISHED", genre="CONCERT",
        )
        data = self.client.get("/api/performances/").json()["data"]
        names = [row.get("performance_name") for row in (data["results"] if isinstance(data, dict) and "results" in data else data)]
        self.assertIn("새 공연", names)


@override_settings(MICROCACHE_SECONDS=0)
class MicroCacheDisabledTests(TestCase):
    def test_zero_seconds_disables_cache(self):
        self.client.get("/api/performances/")
        with self.assertNumQueries(1):
            self.client.get("/api/performances/")
