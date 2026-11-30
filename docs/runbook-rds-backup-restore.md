# RDS·EFS 백업·복원 Runbook (AWS Backup)

- 대상: `linkticket-dev-mariadb` (MariaDB 10.11, db.t3.medium, Single-AZ, KMS 암호화), EFS `linkticket-media` (데이터 KMS 키 암호화, 11/27 추가)
- 담당: 선웅 (계획서 6.1 P1 "AWS Backup RDS 복원 테스트(엔드포인트 전환 포함)·운영 Runbook", 12/09)
- Terraform: `terraform/linkticket-data-layer/terraform/environments/dev/backup` (state `dev/backup`)
- 모든 명령은 PowerShell, `$env:AWS_PROFILE = "linkticket-c"` 기준
- 실행 기록: **RDS 복원 테스트 11/30 통과** (RTO 9.2분, 데이터 일치, 증적 `2026-11-30_eks/35~36`), **PITR 11/30 통과** (표식 복구, 복원 12.6분, 복원 시점 지연 8.2분, 증적 39). 결과는 5절

## 0. 백업 구성 요약

| 항목 | 값 | 이유 |
|---|---|---|
| 백업 볼트 | `linkticket-dev-backup-vault` (데이터 계층 KMS 키) | 복구 지점이 남아 있으면 볼트 삭제가 실패해 실수로 지워지지 않음 |
| 일정 | 평일 14:00 KST (`cron(0 5 ? * MON-FRI *)`), 시작 60분·완료 180분 | **정지된 RDS는 백업 불가** → RDS가 켜져 있는 팀 작업 시간에 실행 |
| RDS 자동 백업 창 | 02:00~02:30 KST (17:00~17:30 UTC) | AWS Backup 일정과 1시간 이상 떨어져 있어 충돌 없음 |
| 보관 | 7일 | dev 비용 기준 |
| 대상 지정 | RDS ARN 1개 + EFS ARN 1개 (선택 2개) | 태그 기반 선택은 다른 리소스가 섞일 수 있음 |
| 서비스 역할 | `linkticket-dev-backup-role` (AWS 관리형 Backup·Restore 정책) | 백업·복원 모두 이 역할로 수행 |

> 11/27 14:00 첫 예약 백업: RDS·EFS 모두 `COMPLETED` (증적 `2026-11-27_eks/34_backup_jobs.txt`).
>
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

## 3. RDS 복원 테스트 (클러스터가 떠 있는 날)

소요: 약 30분 (11/30 실측: 복원 8.6분, 전환 0.6분, 되돌리기 0.6분, 인스턴스 삭제 약 5분). 3-3 전환 때 main·booking이 롤링 재시작되므로 **다른 팀원 작업(격리 실증·부하 테스트)과 겹치지 않게** 하고, 시작 전에 팀에 알린다.

### 3-1. 복원 시작 → 새 인스턴스 생성 (원본은 그대로 둔다)

복원 인스턴스는 원본과 같은 서브넷 그룹·보안 그룹·파라미터 그룹을 쓴다. 그래야 EKS 파드가 같은 규칙으로 접속할 수 있고, TLS 강제(`require_secure_transport=1`)도 유지된다.

이 창은 3-4가 끝날 때까지 닫지 않는다(`$T0`, `$RESTORED` 변수를 계속 쓴다).

```powershell
$env:AWS_PROFILE = "linkticket-c"; $env:AWS_DEFAULT_REGION = "ap-northeast-2"
$EV = "docs\evidence\<날짜>_eks"

# 가장 최근 RDS 복구 지점 (2절 수동 백업을 했다면 그 RecoveryPoint)
$RP = aws backup list-recovery-points-by-backup-vault --backup-vault-name linkticket-dev-backup-vault --by-resource-type RDS --query "sort_by(RecoveryPoints,&CreationDate)[-1].RecoveryPointArn" --output text
$RP_TIME = aws backup list-recovery-points-by-backup-vault --backup-vault-name linkticket-dev-backup-vault --by-resource-type RDS --query "sort_by(RecoveryPoints,&CreationDate)[-1].CreationDate" --output text
"$RP / $RP_TIME"                    # arn:aws:rds:ap-northeast-2:...:snapshot:awsbackup:job-...

$SRC = aws rds describe-db-instances --db-instance-identifier linkticket-dev-mariadb --query "DBInstances[0].{Subnet:DBSubnetGroup.DBSubnetGroupName,Param:DBParameterGroups[0].DBParameterGroupName,SG:VpcSecurityGroups[0].VpcSecurityGroupId}" | ConvertFrom-Json
$SRC

$T0 = Get-Date
aws rds restore-db-instance-from-db-snapshot `
  --db-instance-identifier linkticket-dev-mariadb-restore `
  --db-snapshot-identifier $RP `
  --db-instance-class db.t3.medium `
  --db-subnet-group-name $SRC.Subnet `
  --vpc-security-group-ids $SRC.SG `
  --db-parameter-group-name $SRC.Param `
  --no-multi-az --no-publicly-accessible --no-deletion-protection `
  --tags Key=Project,Value=linkticket Key=Purpose,Value=restore-test --query "DBInstance.DBInstanceStatus"
aws rds wait db-instance-available --db-instance-identifier linkticket-dev-mariadb-restore
$T1 = Get-Date
$RESTORED = aws rds describe-db-instances --db-instance-identifier linkticket-dev-mariadb-restore --query "DBInstances[0].Endpoint.Address" --output text
"복구 지점 $RP ($RP_TIME)`n복원 시작 $T0 / 완료 $T1 / 소요 {0:N1}분" -f ($T1 - $T0).TotalMinutes   # 증적 35는 3-4 끝에서 한 번에 저장
```

`aws rds wait`는 30분이 지나면 시간 초과로 끝난다(11/30 실측은 8.6분). 그때는 같은 명령을 한 번 더 실행한다(`$T0`은 그대로 둔다).

### 3-2. 데이터 검증 (원본과 비교)

RDS는 EKS 서브넷에서만 접속할 수 있으므로, 실행 중인 main 파드에서 접속 대상만 바꿔 조회한다. 앱 계정(ticket_app)과 비밀번호는 스냅샷 안에 그대로 있다.

```powershell
$Q = "from catalog.models import Seat; from reservations.models import Reservation; from django.contrib.auth import get_user_model as U; print('members', U().objects.count(), 'seats', Seat.objects.count(), 'reservations', Reservation.objects.count())"
"[원본]"  | Out-File -Encoding utf8 "$EV\36_restore_data_compare.txt"
kubectl -n linkticket exec deploy/linkticket-main -- env METRICS_ENABLED=False PROMETHEUS_MULTIPROC_DIR= python manage.py shell -c $Q | Out-File -Append -Encoding utf8 "$EV\36_restore_data_compare.txt"
"[복원]"  | Out-File -Append -Encoding utf8 "$EV\36_restore_data_compare.txt"
kubectl -n linkticket exec deploy/linkticket-main -- env METRICS_ENABLED=False PROMETHEUS_MULTIPROC_DIR= DB_HOST=$RESTORED python manage.py shell -c $Q | Out-File -Append -Encoding utf8 "$EV\36_restore_data_compare.txt"
Get-Content -Encoding utf8 "$EV\36_restore_data_compare.txt"
```

정상: 두 결과가 같거나, 복구 지점(`$RP_TIME`) 이후에 생긴 데이터만큼만 차이 난다. 이 차이가 RPO로 잃는 데이터다.

### 3-3. 엔드포인트 전환 (앱이 복원 DB로 서비스)

앱은 시크릿 `linkticket/dev/db-app`을 `envFrom`으로 받아 `DB_HOST`를 읽는다. 쿠버네티스에서는 **`env`에 직접 적은 값이 `envFrom`보다 우선**하므로, Deployment에 `DB_HOST`만 덮어쓰면 시크릿을 건드리지 않고 전환할 수 있다.

- 시크릿 값을 꺼내지 않는다(`get-secret-value` 금지). 이 방식은 비밀번호를 한 번도 다루지 않는다.
- Argo CD는 `selfHeal: false`라 이 변경을 되돌리지 않는다. 전환 중에는 앱이 OutOfSync로 보이며, 3-4에서 원래대로 돌아온다.
- 전환 중에 쓴 데이터(예매 등)는 3-4에서 원본으로 돌아가면 사라진다. 테스트 데이터만 쓴다.

```powershell
$T2 = Get-Date
kubectl -n linkticket set env deploy/linkticket-main deploy/linkticket-booking DB_HOST=$RESTORED
kubectl -n linkticket rollout status deploy/linkticket-main --timeout=5m
kubectl -n linkticket rollout status deploy/linkticket-booking --timeout=5m
$T3 = Get-Date
"전환 시작 $T2 / 완료 $T3 / 소요 {0:N1}분" -f ($T3 - $T2).TotalMinutes
```

확인:

```powershell
$ALB = kubectl -n linkticket get ingress linkticket -o jsonpath="{.status.loadBalancer.ingress[0].hostname}"
curl.exe -s -w " %{http_code}`n" http://$ALB/ready
kubectl -n linkticket exec deploy/linkticket-main -- printenv DB_HOST       # 복원 인스턴스 주소
kubectl -n linkticket exec deploy/linkticket-booking -- printenv DB_HOST    # 복원 인스턴스 주소
```

필요하면 k6 스모크(`smoke.js`)나 정합성 테스트(`seat_hold_race.js`)를 한 번 돌려, 복원 DB에서도 같은 결과(15/15, 성공 1·거절 99·5xx 0)인지 확인한다.

### 3-4. 원래대로 되돌리기

`DB_HOST-`는 덮어쓴 값만 지운다. 그러면 다시 시크릿(`envFrom`)의 원본 주소를 쓴다.

```powershell
$T4 = Get-Date
kubectl -n linkticket set env deploy/linkticket-main deploy/linkticket-booking DB_HOST-
kubectl -n linkticket rollout status deploy/linkticket-main --timeout=5m
kubectl -n linkticket rollout status deploy/linkticket-booking --timeout=5m
$T5 = Get-Date

$readyAfter  = curl.exe -s -w " %{http_code}" http://$ALB/ready
$hostMain    = kubectl -n linkticket exec deploy/linkticket-main -- printenv DB_HOST       # 원본 주소 (linkticket-dev-mariadb...)
$hostBooking = kubectl -n linkticket exec deploy/linkticket-booking -- printenv DB_HOST
$envNames    = kubectl -n linkticket get deploy linkticket-main linkticket-booking -o jsonpath="{range .items[*]}{.metadata.name}{': '}{.spec.template.spec.containers[0].env[*].name}{'\n'}{end}"   # DB_HOST가 목록에 없어야 함
$readyAfter; $hostMain; $hostBooking; $envNames

# 복원 인스턴스 삭제 (비용 발생 중지)
aws rds delete-db-instance --db-instance-identifier linkticket-dev-mariadb-restore --skip-final-snapshot --delete-automated-backups --query "DBInstance.DBInstanceStatus"
```

증적 35 저장 (같은 창에서, 변수가 남아 있을 때):

```powershell
@"
[RDS 복원 테스트 - $(Get-Date -Format 'yyyy-MM-dd')]
복구 지점: $RP
복구 지점 시각: $RP_TIME
복원: $T0 -> $T1 ($('{0:N1}' -f ($T1 - $T0).TotalMinutes)분)
엔드포인트 전환: $T2 -> $T3 ($('{0:N1}' -f ($T3 - $T2).TotalMinutes)분)
RTO 합계(복원+전환): $('{0:N1}' -f (($T1 - $T0) + ($T3 - $T2)).TotalMinutes)분
전환 후 DB_HOST(main/booking): $RESTORED
되돌리기: $T4 -> $T5 ($('{0:N1}' -f ($T5 - $T4).TotalMinutes)분)
되돌린 후 /ready: $readyAfter
되돌린 후 DB_HOST(main): $hostMain
되돌린 후 DB_HOST(booking): $hostBooking
되돌린 후 env 이름:
$envNames
복원 인스턴스: 삭제 요청
"@ | Out-File -Encoding utf8 "$EV\35_restore_rto.txt"
```

마무리:

```powershell
aws rds wait db-instance-deleted --db-instance-identifier linkticket-dev-mariadb-restore
aws rds describe-db-instances --query "DBInstances[].DBInstanceIdentifier"     # linkticket-dev-mariadb 하나만
```

되돌린 뒤 Argo CD 앱이 다시 Synced인지 확인한다. OutOfSync가 남아 있으면 `DB_HOST`가 아직 남아 있는 것이다.
테스트 전에 수동 스냅샷을 찍었다면 확인이 끝난 뒤 지운다(수동 스냅샷은 자동으로 지워지지 않는다): `aws rds delete-db-snapshot --db-snapshot-identifier <이름>`

### 3-5. 시점 복원(PITR)으로 RPO 검증

AWS Backup 일일 백업만 쓰면 RPO가 최대 하루다. RDS 자동 백업(보관 7일)이 켜져 있으면 **트랜잭션 로그로 수 분 전까지** 복원할 수 있다. 계획서 6.2 목표(RPO ≤ 5분, PITR)는 이 절로 검증한다.

방법: 원본에 **표식 1건**을 쓰고 → "최근 복원 가능 시각"이 표식 시각을 넘을 때까지 기다린 뒤 → PITR 복원 → 복원 DB에 표식이 있는지 확인한다. 복원·비교까지는 서비스 영향이 없다(엔드포인트 전환은 3-3과 같으므로 생략 가능).

> PowerShell 변수는 **대소문자를 구분하지 않는다.** `$ev`와 `$EV`는 같은 변수이므로 이벤트는 `$events`처럼 다른 이름으로 받는다.

```powershell
$env:AWS_PROFILE = "linkticket-c"; $env:AWS_DEFAULT_REGION = "ap-northeast-2"
$EV = "docs\evidence\<날짜>_eks"
aws rds describe-db-instances --db-instance-identifier linkticket-dev-mariadb --query "DBInstances[0].{Retention:BackupRetentionPeriod,Latest:LatestRestorableTime}"   # Retention 1 이상

# 1) 표식: 로그인 불가 계정 (Member.is_active는 읽기 전용 속성이라 지정하지 않는다)
$MARK = "pitr_marker_$(Get-Date -Format HHmmss)"
kubectl -n linkticket exec deploy/linkticket-main -- env METRICS_ENABLED=False PROMETHEUS_MULTIPROC_DIR= python manage.py shell -c "from django.contrib.auth import get_user_model as U; u=U()(username='$MARK', email='$MARK@example.invalid', first_name='pitr'); u.set_unusable_password(); u.save(); print('written', u.pk, u.username)"
$TW = (Get-Date).ToUniversalTime()

# 2) 최근 복원 가능 시각이 표식 시각을 넘을 때까지 대기 (약 5분 단위로 갱신)
do {
  $LATEST = [datetime]::Parse((aws rds describe-db-instances --db-instance-identifier linkticket-dev-mariadb --query "DBInstances[0].LatestRestorableTime" --output text)).ToUniversalTime()
  "{0:HH:mm:ss} latest={1:HH:mm:ss} (표식 {2:HH:mm:ss})" -f (Get-Date), $LATEST, $TW
  if ($LATEST -le $TW) { Start-Sleep 30 }
} while ($LATEST -le $TW)

# 3) PITR 복원
$SRC = aws rds describe-db-instances --db-instance-identifier linkticket-dev-mariadb --query "DBInstances[0].{Subnet:DBSubnetGroup.DBSubnetGroupName,Param:DBParameterGroups[0].DBParameterGroupName,SG:VpcSecurityGroups[0].VpcSecurityGroupId}" | ConvertFrom-Json
$TFAIL = (Get-Date).ToUniversalTime()      # 장애 발생 시각으로 간주
$T0 = Get-Date
aws rds restore-db-instance-to-point-in-time `
  --source-db-instance-identifier linkticket-dev-mariadb `
  --target-db-instance-identifier linkticket-dev-mariadb-pitr `
  --use-latest-restorable-time `
  --db-instance-class db.t3.medium `
  --db-subnet-group-name $SRC.Subnet `
  --vpc-security-group-ids $SRC.SG `
  --db-parameter-group-name $SRC.Param `
  --no-multi-az --no-publicly-accessible --no-deletion-protection `
  --tags Key=Project,Value=linkticket Key=Purpose,Value=pitr-test --query "DBInstance.DBInstanceStatus"
aws rds wait db-instance-available --db-instance-identifier linkticket-dev-mariadb-pitr
$T1 = Get-Date
$PITR = aws rds describe-db-instances --db-instance-identifier linkticket-dev-mariadb-pitr --query "DBInstances[0].Endpoint.Address" --output text

# 4) 표식 확인 + 건수 비교
$Q = "from django.contrib.auth import get_user_model as U; from catalog.models import Seat; from reservations.models import Reservation; print('marker', U().objects.filter(username='$MARK').exists(), 'members', U().objects.count(), 'seats', Seat.objects.count(), 'reservations', Reservation.objects.count())"
$orig = kubectl -n linkticket exec deploy/linkticket-main -- env METRICS_ENABLED=False PROMETHEUS_MULTIPROC_DIR= python manage.py shell -c $Q
$rest = kubectl -n linkticket exec deploy/linkticket-main -- env METRICS_ENABLED=False PROMETHEUS_MULTIPROC_DIR= DB_HOST=$PITR python manage.py shell -c $Q
$events = aws rds describe-events --source-identifier linkticket-dev-mariadb-pitr --source-type db-instance --duration 120 --query "Events[].[Date,Message]" --output text   # "Restored from ... to <시각>" = 실제 복원 시점
$orig; $rest; $events | Select-String "Restored from"
```

정상: 복원 DB에 `marker True`, 건수가 원본과 같다.

증적 저장 후 정리:

```powershell
@"
[RDS PITR 복원 테스트 - $(Get-Date -Format 'yyyy-MM-dd')]
표식: $MARK (쓴 시각 UTC $TW)
요청 시 최근 복원 가능 시각(UTC): $LATEST
복원 요청 시각(UTC, 장애 가정): $TFAIL
복원 시점 지연(장애 - 복원 가능 시각): $('{0:N1}' -f ($TFAIL - $LATEST).TotalMinutes)분
PITR 복원 소요: $T0 -> $T1 ($('{0:N1}' -f ($T1 - $T0).TotalMinutes)분)
--- 원본 ---
$($orig -join "`n")
--- PITR 복원 ---
$($rest -join "`n")
--- RDS 이벤트 ---
$($events -join "`n")
"@ | Out-File -Encoding utf8 "$EV\39_pitr_rpo.txt"

# 표식 삭제(원본) + PITR 인스턴스 삭제
kubectl -n linkticket exec deploy/linkticket-main -- env METRICS_ENABLED=False PROMETHEUS_MULTIPROC_DIR= python manage.py shell -c "from django.contrib.auth import get_user_model as U; print(U().objects.filter(username='$MARK').delete(), U().objects.count())"
aws rds delete-db-instance --db-instance-identifier linkticket-dev-mariadb-pitr --skip-final-snapshot --delete-automated-backups --query "DBInstance.DBInstanceStatus"
aws rds wait db-instance-deleted --db-instance-identifier linkticket-dev-mariadb-pitr
```

RPO 해석: RDS는 트랜잭션 로그를 약 5분 주기로 올리므로 "최근 복원 가능 시각"은 현재보다 수 분 늦다. 측정 시점에 따라 지연이 0~10분 사이로 달라진다(11/30 실측 8.2분). 더 줄이려면 운영 환경에서 Multi-AZ·Aurora를 검토한다.

## 4. EFS 복원 테스트 (EFS 앱 전환 후)

EFS 복원은 **원본 파일 시스템 안의 새 폴더**(`aws-backup-restore_<시각>`)로 복원한다. 원본 파일은 덮어쓰지 않으므로 서비스 중에도 안전하다. 앱이 `/app/media`에 EFS를 붙인 뒤(values-dev `media.type: pvc`)에 진행한다.

> 이 절은 아직 실행해 보지 않은 초안이다. 첫 실행 결과로 명령과 기대 결과를 고친다.

```powershell
$EFS_RP = aws backup list-recovery-points-by-backup-vault --backup-vault-name linkticket-dev-backup-vault --by-resource-type EFS --query "sort_by(RecoveryPoints,&CreationDate)[-1].RecoveryPointArn" --output text
$ROLE_ARN = aws iam get-role --role-name linkticket-dev-backup-role --query Role.Arn --output text

# 복원 메타데이터는 AWS가 주는 값을 그대로 쓰고, "기존 파일 시스템에 복원"만 지정한다
$meta = aws backup get-recovery-point-restore-metadata --backup-vault-name linkticket-dev-backup-vault --recovery-point-arn $EFS_RP --query RestoreMetadata | ConvertFrom-Json
$meta | Add-Member -Force NoteProperty newFileSystem "false"
$meta
$tmp = New-TemporaryFile
$meta | ConvertTo-Json -Compress | Set-Content -NoNewline -Encoding ascii $tmp

$T0 = Get-Date
$JOB = aws backup start-restore-job --recovery-point-arn $EFS_RP --iam-role-arn $ROLE_ARN --resource-type EFS --metadata file://$tmp --query RestoreJobId --output text
Remove-Item $tmp
aws backup describe-restore-job --restore-job-id $JOB --query "{Status:Status,Created:CreationDate,Done:CompletionDate}"
```

`Status`가 `COMPLETED`가 될 때까지 다시 조회한다. 확인:

```powershell
kubectl -n linkticket exec deploy/linkticket-main -- python -c "import os; print([d for d in os.listdir('/app/media') if d.startswith('aws-backup-restore')])"
```

복원 폴더 안에 원본과 같은 파일이 있으면 정상이다. 확인이 끝나면 복원 폴더는 지운다(용량 비용).

## 5. 결과 기록 (증적)

| 항목 | 측정값 | 비고 |
|---|---|---|
| 백업 작업 소요 | 예약 백업 (11/27 14:00 COMPLETED) | 2절 대신 예약 백업 사용 |
| 복원 소요 (RTO의 DB 부분) | **8.6분** | 3-1 `$T0` → `$T1`, 증적 35 |
| 엔드포인트 전환 소요 | **0.6분** (무중단 롤링) | 3-3 `$T2` → `$T3`, 증적 35 |
| RTO 합계 | **9.2분** | 복원 + 전환 |
| 데이터 일치 | 회원 3001 / 좌석 1000 / 예매 202 (원본과 동일) | 3-2 원본 vs 복원, 증적 36 |
| RPO (일일 백업) | 이번 테스트 손실 0건 (복구 지점 이후 쓰기 없음). 설계상 최대 24시간 | 3-1 |
| **PITR 복원 소요** | **12.6분** (전환 포함 RTO 약 13.2분) | 3-5, 증적 39 |
| **PITR 복원 시점 지연 (RPO)** | **8.2분** (장애 가정 17:03:14 KST, 복원 시점 16:55:00 KST). 표식(16:47:48)은 복구됨. 목표 5분은 이번 1회 측정에서 미달, 로그 업로드 주기에 따라 0~10분 | 3-5, 증적 39 |
| 전환 후 `/ready` | 200 (`db: ok`) | 3-3 |
| 되돌린 후 | `DB_HOST` 원본, env에 `DB_HOST` 없음, `/ready` 200 | 3-4 |
| EFS 복원 | (EFS 앱 전환 후) | 4절 |

11/30 실행 조건: 복구 지점 11/27 14:00 AWS Backup, db.t3.medium, 같은 서브넷·보안·파라미터 그룹.

캡처: Backup 작업 COMPLETED 화면, 복원 인스턴스 available, 3-2 비교 출력, 전환 후 `/ready`, 되돌린 뒤 `DB_HOST`. 시크릿 값이 보이는 화면은 찍지 않는다.

## 6. 장애 대응 메모

| 증상 | 원인 | 조치 |
|---|---|---|
| 예약 백업 `EXPIRED` / `FAILED` | RDS 정지 중 | 정상. 필요하면 RDS 켠 뒤 2절 수동 백업 |
| `Backup job could not start ... too close to the automated backup window` | RDS 자동 백업 창(02:00 KST)과 겹침 | 일정은 14:00 KST라 평소엔 없음. 수동 백업 시각을 옮긴다 |
| 복원 인스턴스에 앱이 접속 못 함 (`OperationalError(2003)`) | 보안 그룹·서브넷 그룹이 원본과 다름 | 3-1의 `$SRC` 값으로 복원했는지 확인 |
| `OperationalError(3159)` | 파라미터 그룹 누락으로 TLS 설정이 다름 | `--db-parameter-group-name` 확인 |
| `AttributeError: property 'is_active' of 'Member' object has no setter` | 회원 모델의 `is_active`는 `member_status`에서 계산되는 읽기 전용 속성 | 표식은 `username`·`email`·`first_name` + `set_unusable_password()`로 만든다 |
| `Out-File : 드라이브를 찾을 수 없습니다` | PowerShell 변수는 대소문자를 구분하지 않아 `$ev`가 `$EV`(증적 경로)를 덮어씀 | 다른 이름(`$events`)을 쓰고 `$EV`를 다시 지정 |
| PITR 대기 중 출력이 한동안 멈춤 | Windows 콘솔 빠른 편집 모드: 창을 클릭하면 실행이 일시정지됨 | 창에서 `Esc`나 오른쪽 클릭으로 해제 |
| 증적 파일이 GitHub에서 깨져 보임 | PowerShell 5의 `Tee-Object`는 UTF-16으로 저장 | 결과를 변수에 모아 마지막에 `Out-File -Encoding utf8`로 한 번에 쓴다 |
| 전환 후에도 원본 주소 | `set env`가 한쪽 Deployment에만 적용됨 | 두 Deployment 모두 `printenv DB_HOST` 확인, 빠진 쪽에 다시 실행 |
| 되돌린 뒤 Argo CD OutOfSync | `DB_HOST-`가 빠진 Deployment가 있음 | 3-4의 env 이름 목록 확인 후 `DB_HOST-` 다시 실행 |
| 복원 인스턴스가 계속 남아 있음 | 삭제 명령 누락 | `aws rds describe-db-instances --db-instance-identifier linkticket-dev-mariadb-restore`로 확인 후 삭제 (Terraform이 관리하지 않는 인스턴스) |
| EFS 복원 `FAILED` (KMS 관련) | 백업 역할이 데이터 KMS 키를 쓸 수 없음 | 데이터 KMS 키 정책의 EFS·Backup 허용 문장 확인 (태환·선웅) |
