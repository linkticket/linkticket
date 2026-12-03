"""
참조: 14.1~14.3절(공연 목록/상세/좌석 선택 화면)
"""
from django.shortcuts import get_object_or_404
from rest_framework import generics, permissions
from rest_framework.views import APIView

from common import metrics
from common import redis_keys as rk
from common.client_ip import get_client_ip
from common.exceptions import RateLimitExceeded, SeatAlreadyHeld, SeatAlreadyReserved
from common.microcache import MicroCacheMixin
from common.mixins import EnvelopeMixin
from common.permissions import IsStaffOrAdmin
from common.response import success_response

from . import services
from .models import Performance, PerformanceSchedule, Seat
from .serializers import (
    PerformanceDetailSerializer,
    PerformanceListSerializer,
    PerformanceScheduleSerializer,
    SeatSerializer,
)


class PerformanceListView(EnvelopeMixin, MicroCacheMixin, generics.ListAPIView):
    """GET /api/performances/ — 14.1절"""

    serializer_class = PerformanceListSerializer
    permission_classes = [permissions.AllowAny]

    def get_queryset(self):
        qs = Performance.objects.all()
        status_param = self.request.query_params.get("status")
        if status_param:
            qs = qs.filter(performance_status=status_param)
        return qs


class PerformanceDetailView(EnvelopeMixin, MicroCacheMixin, generics.RetrieveAPIView):
    """GET /api/performances/{id}/ — 14.2절"""

    queryset = Performance.objects.all()
    serializer_class = PerformanceDetailSerializer
    lookup_url_kwarg = "performance_id"
    lookup_field = "performance_id"
    permission_classes = [permissions.AllowAny]


class PerformanceScheduleListView(EnvelopeMixin, MicroCacheMixin, generics.ListAPIView):
    """GET /api/performances/{id}/schedules/ — 14.2절"""

    serializer_class = PerformanceScheduleSerializer
    permission_classes = [permissions.AllowAny]

    def get_queryset(self):
        return PerformanceSchedule.objects.filter(performance_id=self.kwargs["performance_id"])


class ScheduleSeatListView(EnvelopeMixin, generics.ListAPIView):
    """GET /api/schedules/{id}/seats/ — 14.3절"""

    serializer_class = SeatSerializer
    permission_classes = [permissions.AllowAny]

    def get_queryset(self):
        return Seat.objects.filter(schedule_id=self.kwargs["schedule_id"])


class SeatHoldView(APIView):
    """POST/DELETE /api/seats/{id}/hold/ — 14.3절, 5.1절, 6.4절

    3차 수정
    - 로그인 필수: 2차는 권한 클래스가 없어 비로그인 요청이 request.user.member_id에서 500을 냈다
    - 없는 좌석: Seat.DoesNotExist 500 → 404
    - 클라이언트 IP: REMOTE_ADDR(=ALB IP) 대신 X-Forwarded-For 기반 (common/client_ip.py)
    """

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, seat_id):
        seat = get_object_or_404(Seat, pk=seat_id)
        client_ip = get_client_ip(request)
        with metrics.observe(metrics.SEAT_HOLD, {
            SeatAlreadyHeld: "conflict",
            SeatAlreadyReserved: "already_reserved",
            RateLimitExceeded: "rate_limited",
        }, "success"):
            services.hold_seat(request.user.member_id, seat.schedule_id, seat_id, client_ip)
        return success_response({"seat_id": seat_id, "held_for_seconds": rk.SEAT_HOLD_TTL_SECONDS})

    def delete(self, request, seat_id):
        seat = get_object_or_404(Seat, pk=seat_id)
        services.release_seat_hold(request.user.member_id, seat.schedule_id, seat_id)
        return success_response()


class StaffPerformanceCreateView(EnvelopeMixin, generics.CreateAPIView):
    """POST /api/staff/performances/ — 11.1절 공연 관리. STAFF/ADMIN 공용
    (직원 페이지 '공연 올리기')."""

    queryset = Performance.objects.all()
    serializer_class = PerformanceDetailSerializer
    permission_classes = [IsStaffOrAdmin]


class StaffPerformanceUpdateView(EnvelopeMixin, generics.UpdateAPIView):
    """PATCH /api/staff/performances/{id}/"""

    queryset = Performance.objects.all()
    serializer_class = PerformanceDetailSerializer
    lookup_url_kwarg = "performance_id"
    lookup_field = "performance_id"
    permission_classes = [IsStaffOrAdmin]


class StaffPerformanceScheduleCreateView(EnvelopeMixin, generics.CreateAPIView):
    """POST /api/staff/performances/{performance_id}/schedules/ — 회차 등록.
    공연은 회차가 하나 이상 있어야 좌석 판매가 가능하므로 '공연 올리기' 플로우의
    필수 다음 단계다."""

    serializer_class = PerformanceScheduleSerializer
    permission_classes = [IsStaffOrAdmin]

    def perform_create(self, serializer):
        serializer.save(performance_id=self.kwargs["performance_id"])


class StaffSeatBulkCreateView(APIView):
    """POST /api/staff/schedules/{schedule_id}/seats/ — 좌석 일괄 등록.
    요청 바디: {"seats": [{"seat_number": "A1", "seat_grade": "VIP", "seat_price": 150000}, ...]}"""

    permission_classes = [IsStaffOrAdmin]

    def post(self, request, schedule_id):
        seats_data = request.data.get("seats", [])
        for row in seats_data:
            row["schedule"] = schedule_id
        serializer = SeatSerializer(data=seats_data, many=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return success_response(serializer.data, status=201)
