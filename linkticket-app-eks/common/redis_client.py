"""
Redis 연결 지점. 참조: 개발 기능 명세서 v2.0 1.3절

이 모듈 하나만 통해서 Redis에 접근한다. 다른 파일에서 redis.Redis(...)를
직접 생성하지 않는다.

3차(EKS): ElastiCache는 전송 중 암호화 + AUTH 토큰을 쓰므로 REDIS_URL이
rediss://:<token>@<host>:6379/0 형식이다. redis-py가 URL만으로 TLS를 처리하며,
서버 인증서는 이미지의 시스템 CA(ca-certificates)로 검증한다.
redis-py는 실제 명령을 실행할 때 연결하므로 Redis가 없는 main 파드에서도 import는 안전하다.
"""
import os

import redis
from django.conf import settings

redis_client = redis.Redis.from_url(
    getattr(settings, "REDIS_URL", "redis://127.0.0.1:6379/0"),
    decode_responses=True,
    socket_connect_timeout=float(os.environ.get("REDIS_CONNECT_TIMEOUT", "2")),
    socket_timeout=float(os.environ.get("REDIS_SOCKET_TIMEOUT", "2")),
    health_check_interval=30,
    retry_on_timeout=False,  # 좌석 선점은 중복 실행되면 안 되므로 자동 재시도하지 않는다
)
