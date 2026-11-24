"""LINKTICKET 비즈니스 메트릭 (Prometheus).

수집 경로: 파드 9102/TCP /metrics (gunicorn master가 노출, deploy/gunicorn.eks.conf.py)
- 앱 포트(8000)에는 /metrics가 없다 → ALB로 외부 노출되지 않음
- gunicorn worker 여러 개의 값을 PROMETHEUS_MULTIPROC_DIR로 합산(멀티프로세스 모드)
- Prometheus ServiceMonitor(namespace monitoring, release=kube-prometheus-stack)가 수집하며,
  Service 라벨 app(main|booking)이 메트릭 라벨로 붙는다(targetLabels)

계획서 6.2절 정합성 지표 예시 (Grafana)
  sum by (result) (increase(linkticket_seat_hold_total[5m]))
  → result="success" 1건, result="conflict" 99건이면 "동일 좌석 100건 → 1 성공 · 99 거절"
"""
from prometheus_client import Counter

SEAT_HOLD = Counter(
    "linkticket_seat_hold",
    "Seat hold attempts by result (success | conflict | already_reserved | rate_limited | error)",
    ["result"],
)

RESERVATION_CREATE = Counter(
    "linkticket_reservation_create",
    "Reservation create requests by result (created | idempotent_replay | hold_missing | error)",
    ["result"],
)

PAYMENT_CONFIRM = Counter(
    "linkticket_payment_confirm",
    "Payment confirm requests by result (paid | idempotent_replay | seat_conflict | not_payable | failed | error)",
    ["result"],
)


def observe(counter, result_by_exception, success_result):
    """뷰 본문을 감싸 결과별로 카운터를 올리는 컨텍스트 매니저.

    result_by_exception: {예외 클래스: result 라벨}. 매칭되지 않는 예외는 "error".
    본문이 예외 없이 끝나면 success_result (callable이면 호출 결과)를 쓴다.
    """
    return _Observe(counter, result_by_exception, success_result)


class _Observe:
    def __init__(self, counter, result_by_exception, success_result):
        self.counter = counter
        self.mapping = result_by_exception
        self.success_result = success_result
        self.result = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            label = self.result or (self.success_result() if callable(self.success_result) else self.success_result)
        else:
            label = next((name for cls, name in self.mapping.items() if issubclass(exc_type, cls)), "error")
        self.counter.labels(result=label).inc()
        return False  # 예외는 그대로 전파
