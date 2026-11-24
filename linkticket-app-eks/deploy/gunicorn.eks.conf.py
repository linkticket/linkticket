"""Gunicorn 설정 (EKS 컨테이너).

DB 연결 수 산정(계획서 6.2절): Django는 MySQL 커넥션 풀이 없고 worker 1개가 영속 연결 1개를 쓴다.
  파드당 DB 연결 = GUNICORN_WORKERS
  booking 50파드 × 3 + main 5파드 × 3 = 165  (ticket_app MAX_USER_CONNECTIONS 200, db.t3.medium max_connections 약 340)
"""
import os

bind = "0.0.0.0:" + os.environ.get("PORT", "8000")

workers = int(os.environ.get("GUNICORN_WORKERS", "3"))
threads = 1  # 스레드를 늘리면 worker당 DB 연결도 늘어나므로 1로 고정
worker_class = "sync"

timeout = int(os.environ.get("GUNICORN_TIMEOUT", "30"))
graceful_timeout = int(os.environ.get("GUNICORN_GRACEFUL_TIMEOUT", "20"))  # terminationGracePeriodSeconds보다 짧게

# ALB idle timeout(기본 60초)보다 길어야 한다. 짧으면 ALB가 닫힌 연결을 재사용해 간헐적 502가 난다.
keepalive = int(os.environ.get("GUNICORN_KEEPALIVE", "75"))

# 메모리 누수 대비 주기적 worker 교체 (동시 교체 방지 jitter)
max_requests = int(os.environ.get("GUNICORN_MAX_REQUESTS", "2000"))
max_requests_jitter = 200

# readOnlyRootFilesystem 대응: worker heartbeat 파일을 메모리 파일시스템에 둔다
worker_tmp_dir = "/dev/shm"

accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("GUNICORN_LOG_LEVEL", "info")
access_log_format = '%(h)s xff="%({x-forwarded-for}i)s" "%(r)s" %(s)s %(b)s %(M)sms'
capture_output = True

# 파드에는 ALB(퍼블릭 서브넷)에서만 들어오도록 NetworkPolicy가 제한한다(계획서 6.3절 5번).
# 그 전제에서 X-Forwarded-Proto 를 신뢰한다. 클라이언트 IP 판별은 앱(common/client_ip.py)이 별도로 한다.
forwarded_allow_ips = os.environ.get("GUNICORN_FORWARDED_ALLOW_IPS", "*")


# ---------------------------------------------------------------------------
# Prometheus 메트릭 (9102/TCP /metrics) - 멀티프로세스 모드
#   worker 여러 개가 각자 PROMETHEUS_MULTIPROC_DIR에 값을 기록하고,
#   master가 그 파일들을 합산해 9102에서 노출한다. 앱 포트(8000)와 분리되어 ALB로 노출되지 않는다.
#   PROMETHEUS_MULTIPROC_DIR이 없으면(로컬 runserver 등) 메트릭 서버를 띄우지 않는다.
# ---------------------------------------------------------------------------
METRICS_PORT = int(os.environ.get("METRICS_PORT", "9102"))
PROM_DIR = os.environ.get("PROMETHEUS_MULTIPROC_DIR", "").strip()


def on_starting(server):
    # 이전 실행(컨테이너 재시작)의 값이 섞이지 않도록 시작 시 비운다
    if PROM_DIR:
        import shutil

        shutil.rmtree(PROM_DIR, ignore_errors=True)
        os.makedirs(PROM_DIR, exist_ok=True)


def when_ready(server):
    if not PROM_DIR:
        server.log.info("PROMETHEUS_MULTIPROC_DIR not set; metrics endpoint disabled")
        return
    from prometheus_client import CollectorRegistry, start_http_server
    from prometheus_client import multiprocess

    registry = CollectorRegistry()
    multiprocess.MultiProcessCollector(registry)
    start_http_server(METRICS_PORT, addr="0.0.0.0", registry=registry)
    server.log.info("Prometheus metrics on :%s/metrics", METRICS_PORT)


def child_exit(server, worker):
    # 종료된 worker의 live gauge 파일 정리 (max_requests로 worker가 교체될 때)
    if PROM_DIR:
        from prometheus_client import multiprocess

        multiprocess.mark_process_dead(worker.pid)
