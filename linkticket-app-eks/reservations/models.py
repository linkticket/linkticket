"""
참조: 개발 기능 명세서 v2.0 3.2절(reservation, reservation_seat)
"""
from django.db import models

from accounts.models import Member
from catalog.models import PerformanceSchedule, Seat


class ReservationStatus(models.TextChoices):
    PENDING_PAYMENT = "PENDING_PAYMENT", "결제 대기"
    CONFIRMED = "CONFIRMED", "예매 확정"
    CANCELLED = "CANCELLED", "취소"
    EXPIRED = "EXPIRED", "시간 초과"
    REFUNDED = "REFUNDED", "환불 완료"


class Reservation(models.Model):
    reservation_id = models.AutoField(primary_key=True)
    member = models.ForeignKey(Member, on_delete=models.PROTECT, db_column="member_id", related_name="reservations")
    schedule = models.ForeignKey(PerformanceSchedule, on_delete=models.PROTECT, db_column="schedule_id")
    reservation_code = models.CharField(max_length=50, unique=True)
    reservation_time = models.DateTimeField(auto_now_add=True)
    total_amount = models.IntegerField()
    reservation_status = models.CharField(
        max_length=20, choices=ReservationStatus.choices, default=ReservationStatus.PENDING_PAYMENT
    )
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    # 3차: 같은 요청(더블클릭·네트워크 재시도)이 예매를 두 번 만들지 않도록 클라이언트가 보낸 Idempotency-Key 저장
    idempotency_key = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        db_table = "reservation"
        constraints = [
            # NULL은 UNIQUE 대상이 아니므로 키를 보내지 않은 기존 요청에는 영향이 없다
            models.UniqueConstraint(fields=["member", "idempotency_key"], name="uniq_reservation_member_idem_key"),
        ]


class ReservationSeat(models.Model):
    reservation_seat_id = models.AutoField(primary_key=True)
    reservation = models.ForeignKey(
        Reservation, on_delete=models.CASCADE, db_column="reservation_id", related_name="reservation_seats"
    )
    seat = models.ForeignKey(Seat, on_delete=models.PROTECT, db_column="seat_id")
    price = models.IntegerField()
    # 3차: 확정(CONFIRMED)된 좌석에만 seat_id를 채우고 취소·환불 시 NULL로 되돌린다.
    # UNIQUE이므로 같은 좌석이 두 번 확정되는 것을 DB가 최종적으로 거부한다(Redis 락 유실·버그 대비 최종 방어선).
    # 명세서 3.1-13절이 seat_id에 UNIQUE를 두지 않은 이유(취소 후 재판매)는 NULL 처리로 그대로 지켜진다.
    active_seat_key = models.IntegerField(null=True, blank=True, unique=True, db_column="active_seat_id")

    class Meta:
        db_table = "reservation_seat"
        # 명세서 3.1-13절: DB 레벨 UNIQUE(seat_id)는 두지 않는다. 동시성 제어는
        # catalog.services(Redis Lock) + payments.services(select_for_update())로 보장한다.
        # 3차: 위 두 단계에 active_seat_id UNIQUE를 최종 방어선으로 추가했다.
