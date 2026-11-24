"""프록시 뒤에서 실제 클라이언트 IP 판별.

EKS에서는 모든 요청이 ALB를 거쳐 들어오므로 REMOTE_ADDR = ALB 노드 IP 이다.
2차 코드처럼 REMOTE_ADDR로 레이트리밋을 걸면 전체 사용자가 ALB IP 하나로 묶여 즉시 429가 난다.

ALB는 X-Forwarded-For 맨 뒤에 자신에게 접속한 클라이언트 IP를 덧붙인다.
따라서 신뢰하는 프록시 수(NUM_PROXIES)만큼 오른쪽에서 센 값이 실제 클라이언트 IP다.
왼쪽 값은 클라이언트가 위조할 수 있으므로 절대 쓰지 않는다.
"""
from django.conf import settings


def get_client_ip(request) -> str:
    remote_addr = request.META.get("REMOTE_ADDR", "")
    num_proxies = int(getattr(settings, "NUM_PROXIES", 0) or 0)
    if num_proxies <= 0:
        return remote_addr

    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
    if len(hops) >= num_proxies:
        return hops[-num_proxies]
    return remote_addr
