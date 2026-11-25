# RDS 백업·복원 Runbook (AWS Backup)

- 대상: `linkticket-dev-mariadb` (MariaDB 10.11, db.t3.medium, Single-AZ, KMS 암호화)
- 담당: 선웅 (계획서 6.1 P1 "AWS Backup RDS 복원 테스트(엔드포인트 전환 포함)·운영 Runbook", 12/09)
- Terraform: `terraform/linkticket-data-layer/terraform/environments/dev/backup` (state `dev/backup`)
- 모든 명령은 PowerShell, `$env:AWS_PROFILE = "linkticket-c"` 기준

## 0. 백업 구성 요약

| 항목 | 값 | 이유 |
|---|---|---|
| 백업 볼트 | `linkticket-dev-backup-vault` (데이터 계층 KMS 키) | 복구 지점이 남아 있으면 볼트 삭제가 실패해 실수로 지워지지 않음 |
| 일정 | 평일 14:00 KST (`cron(0 5 ? * MON-FRI *)`), 시작 60분·완료 180분 | **정지된 RDS는 백업 불가** → RDS가 켜져 있는 팀 작업 시간에 실행 |
| RDS 자동 백업 창 | 02:00~02:30 KST (17:00~17:30 UTC) | AWS Backup 일정과 1시간 이상 떨어져 있어 충돌 없음 |
| 보관 | 7일 | dev 비용 기준 |
| 대상 지정 | RDS ARN 1개 | 태그 기반 선택은 다른 리소스가 섞일 수 있음 |
| 서비스 역할 | `linkticket-dev-backup-role` (AWS 관리형 Backup·Restore 정책) | 백업·복원 모두 이 역할로 수행 |

> RDS가 정지된 날에는 예약 백업이 실패(EXPIRED)로 남는다. 정상 동작이며, 그날 백업이 필요하면 2절의 수동 백업을 RDS가 켜진 뒤에 실행한다.

## 1. 최초 적용

```powershell
cd terraform\linkticket-data-layer\terraform\environments\dev\backup
$env:AWS_PROFILE = "linkticket-c"
terraform init
terraform validate
terraform plan -out tfplan        # 예상: 6 to add (vault, plan, role, 정책 연결 2, selection)
terraform apply tfplan
Remove-Item tfplan
terraform output
```

## 2. 수동 백업 (복원 테스트 전, RDS가 available일 때)

```powershell
$RDS_ARN  = terraform output -raw rds_arn
$ROLE_ARN = terraform output -raw backup_role_arn
$VAULT    = terraform output -raw backup_vault_name

$JOB = aws backup start-backup-job --backup-vault-name $VAULT --resource-arn $RDS_ARN --iam-role-arn $ROLE_ARN --query BackupJobId --output text
aws backup describe-backup-job --backup-job-id $JOB --query "{State:State,Created:CreationDate,Done:CompletionDate,RecoveryPoint:RecoveryPointArn}"
```

`State`가 `COMPLETED`가 될 때까지(보통 5~15분) 다시 조회한다. `RecoveryPoint` 값을 다음 단계에서 쓴다.

## 3. 복원 테스트 (클러스터가 떠 있는 날)

### 3-1. 복원 시작 → 새 인스턴스 생성 (원본은 그대로 둔다)

복원 인스턴스는 원본과 같은 서브넷 그룹·보안 그룹·파라미터 그룹을 쓴다. 그래야 EKS 파드가 같은 규칙으로 접속할 수 있고, TLS 강제(`require_secure_transport=1`)도 유지된다.

```powershell
$RP = "<2절의 RecoveryPoint ARN>"     # arn:aws:rds:ap-northeast-2:...:snapshot:awsbackup:job-...
$SRC = aws rds describe-db-instances --db-instance-identifier linkticket-dev-mariadb --query "DBInstances[0].{Subnet:DBSubnetGroup.DBSubnetGroupName,Param:DBParameterGroups[0].DBParameterGroupName,SG:VpcSecurityGroups[0].VpcSecurityGroupId}" | ConvertFrom-Json

$T0 = Get-Date
aws rds restore-db-instance-from-db-snapshot `
  --db-instance-identifier linkticket-dev-mariadb-restore `
  --db-snapshot-identifier $RP `
  --db-instance-class db.t3.medium `
  --db-subnet-group-name $SRC.Subnet `
  --vpc-security-group-ids $SRC.SG `
  --db-parameter-group-name $SRC.Param `
  --no-multi-az --no-publicly-accessible --no-deletion-protection `
  --tags Key=Project,Value=linkticket Key=Purpose,Value=restore-test
aws rds wait db-instance-available --db-instance-identifier linkticket-dev-mariadb-restore
$T1 = Get-Date
"복원 소요(RTO 측정): {0:N1}분" -f ($T1 - $T0).TotalMinutes
$RESTORED = aws rds describe-db-instances --db-instance-identifier linkticket-dev-mariadb-restore --query "DBInstances[0].Endpoint.Address" --output text
```

### 3-2. 데이터 검증 (원본과 비교)

RDS는 EKS 서브넷에서만 접속할 수 있으므로, 실행 중인 main 파드에서 접속 대상만 바꿔 조회한다. 앱 계정(ticket_app)과 비밀번호는 스냅샷 안에 그대로 있다.

```powershell
$Q = "from catalog.models import Seat; from reservations.models import Reservation; from django.contrib.auth import get_user_model as U; print('members', U().objects.count(), 'seats', Seat.objects.count(), 'reservations', Reservation.objects.count())"
kubectl -n linkticket exec deploy/linkticket-main -- env METRICS_ENABLED=False PROMETHEUS_MULTIPROC_DIR= python manage.py shell -c $Q
kubectl -n linkticket exec deploy/linkticket-main -- env METRICS_ENABLED=False PROMETHEUS_MULTIPROC_DIR= DB_HOST=$RESTORED python manage.py shell -c $Q
```

정상: 두 결과가 같거나, 백업 시점 이후에 생긴 데이터만큼만 차이 난다(이 차이가 RPO).

### 3-3. 엔드포인트 전환 (앱이 복원 DB로 서비스)

앱은 Secrets Manager `linkticket/dev/db-app`의 `DB_HOST`로 DB를 찾는다. 이 값만 바꾸고 ESO 동기화 → 파드 재시작으로 전환한다.
비밀번호가 화면에 출력되지 않도록 변수 안에서만 다룬다. **값을 출력하거나 캡처하지 않는다.**

```powershell
$SECRET = "linkticket/dev/db-app"
$cur = aws secretsmanager get-secret-value --secret-id $SECRET --query SecretString --output text | ConvertFrom-Json
$ORIGINAL_HOST = $cur.DB_HOST
$cur.DB_HOST = $RESTORED
$tmp = New-TemporaryFile
$cur | ConvertTo-Json -Compress | Set-Content -NoNewline -Encoding ascii $tmp
aws secretsmanager put-secret-value --secret-id $SECRET --secret-string file://$tmp | Out-Null
Remove-Item $tmp

$T2 = Get-Date
kubectl -n linkticket annotate externalsecret linkticket-db-app force-sync=$(Get-Date -UFormat %s) --overwrite
Start-Sleep 15
kubectl -n linkticket rollout restart deploy/linkticket-main deploy/linkticket-booking
kubectl -n linkticket rollout status deploy/linkticket-booking --timeout=5m
$T3 = Get-Date
"전환 소요: {0:N1}분" -f ($T3 - $T2).TotalMinutes
```

확인:

```powershell
$ALB = kubectl -n linkticket get ingress linkticket -o jsonpath="{.status.loadBalancer.ingress[0].hostname}"
curl.exe -s -w " %{http_code}`n" http://$ALB/ready
kubectl -n linkticket exec deploy/linkticket-main -- printenv DB_HOST     # 복원 인스턴스 주소인지 확인
```

필요하면 k6 정합성 테스트(`seat_hold_race.js`)를 한 번 돌려, 복원 DB에서도 성공 1·거절 99·5xx 0인지 확인한다.

### 3-4. 원래대로 되돌리기

```powershell
$cur = aws secretsmanager get-secret-value --secret-id $SECRET --query SecretString --output text | ConvertFrom-Json
$cur.DB_HOST = $ORIGINAL_HOST
$tmp = New-TemporaryFile
$cur | ConvertTo-Json -Compress | Set-Content -NoNewline -Encoding ascii $tmp
aws secretsmanager put-secret-value --secret-id $SECRET --secret-string file://$tmp | Out-Null
Remove-Item $tmp

kubectl -n linkticket annotate externalsecret linkticket-db-app force-sync=$(Get-Date -UFormat %s) --overwrite
Start-Sleep 15
kubectl -n linkticket rollout restart deploy/linkticket-main deploy/linkticket-booking
kubectl -n linkticket rollout status deploy/linkticket-booking --timeout=5m
kubectl -n linkticket exec deploy/linkticket-main -- printenv DB_HOST     # 원본 주소인지 확인

# 복원 인스턴스 삭제 (비용 발생 중지)
aws rds delete-db-instance --db-instance-identifier linkticket-dev-mariadb-restore --skip-final-snapshot --delete-automated-backups
```

되돌린 뒤 `terraform plan`(dev/data)에 시크릿 변경이 나오지 않아야 한다. 나오면 값이 원래대로 돌아오지 않은 것이다.

## 4. 결과 기록 (증적)

| 항목 | 측정값 | 비고 |
|---|---|---|
| 백업 작업 소요 | __분 | 2절 Created → Done |
| 복원 소요 (RTO의 DB 부분) | __분 | 3-1 `$T0` → `$T1` |
| 엔드포인트 전환 소요 | __분 | 3-3 `$T2` → `$T3` |
| 데이터 일치 | 회원 __ / 좌석 __ / 예매 __ | 3-2 원본 vs 복원 |
| RPO | 마지막 백업 시각 ~ 장애 시각 | 일일 백업 기준 최대 24시간 (운영이라면 PITR 연속 백업 검토) |
| 전환 후 `/ready` | 200 / 기타 | 3-3 |

캡처: Backup 작업 COMPLETED 화면, 복원 인스턴스 available, 3-2 비교 출력, 전환 후 `/ready`, 되돌린 뒤 `DB_HOST`. 시크릿 값이 보이는 화면은 찍지 않는다.

## 5. 장애 대응 메모

| 증상 | 원인 | 조치 |
|---|---|---|
| 예약 백업 `EXPIRED` / `FAILED` | RDS 정지 중 | 정상. 필요하면 RDS 켠 뒤 2절 수동 백업 |
| `Backup job could not start ... too close to the automated backup window` | RDS 자동 백업 창(02:00 KST)과 겹침 | 일정은 14:00 KST라 평소엔 없음. 수동 백업 시각을 옮긴다 |
| 복원 인스턴스에 앱이 접속 못 함 (`OperationalError(2003)`) | 보안 그룹·서브넷 그룹이 원본과 다름 | 3-1의 `$SRC` 값으로 복원했는지 확인 |
| `OperationalError(3159)` | 파라미터 그룹 누락으로 TLS 설정이 다름 | `--db-parameter-group-name` 확인 |
| 전환 후에도 원본 주소 | ESO 동기화 전 재시작 | `kubectl -n linkticket get externalsecret`의 갱신 시각 확인 후 다시 재시작 |
