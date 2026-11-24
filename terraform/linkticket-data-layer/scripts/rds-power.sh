#!/usr/bin/env bash
# RDS 야간 Stop / 아침 Start (계획서 6.4절 야간 운영 규칙)
#   down 순서: Argo CD 앱/Ingress 삭제 → Karpenter 노드 회수 → eks destroy → ./rds-power.sh stop
#   up 순서  : ./rds-power.sh start → (network enable_nat=true) → eks apply → Argo CD 동기화
# 주의: 중지된 RDS는 7일 뒤 AWS가 자동으로 다시 시작한다. 스토리지 요금은 중지 중에도 과금된다.
set -euo pipefail

ACTION="${1:-}"
DB_ID="${DB_ID:-linkticket-dev-mariadb}"
REGION="${AWS_REGION:-ap-northeast-2}"
PROFILE_OPT=()
[[ -n "${AWS_PROFILE:-}" ]] && PROFILE_OPT=(--profile "$AWS_PROFILE")

status() {
  aws rds describe-db-instances "${PROFILE_OPT[@]}" --region "$REGION" \
    --db-instance-identifier "$DB_ID" --query 'DBInstances[0].DBInstanceStatus' --output text
}

case "$ACTION" in
  stop)
    [[ "$(status)" == "stopped" ]] && { echo "already stopped"; exit 0; }
    aws rds stop-db-instance "${PROFILE_OPT[@]}" --region "$REGION" --db-instance-identifier "$DB_ID" >/dev/null
    echo "stopping $DB_ID ..."
    ;;
  start)
    [[ "$(status)" == "available" ]] && { echo "already available"; exit 0; }
    aws rds start-db-instance "${PROFILE_OPT[@]}" --region "$REGION" --db-instance-identifier "$DB_ID" >/dev/null
    echo "starting $DB_ID ... (보통 5~10분)"
    aws rds wait db-instance-available "${PROFILE_OPT[@]}" --region "$REGION" --db-instance-identifier "$DB_ID"
    echo "available"
    ;;
  status)
    status
    ;;
  *)
    echo "usage: $0 {stop|start|status}" >&2
    exit 1
    ;;
esac
