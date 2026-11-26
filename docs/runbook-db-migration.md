# 런북: DB 스키마 마이그레이션 (EKS dev)

- 담당: 선웅(데이터 계층) / 배포 연결: 성민님(CI/CD·Argo CD)
- 대상: `ticketing_db` (RDS `linkticket-dev-mariadb`)
- 전제: Argo CD Auto Sync 적용 후(PR #36). DB 계정 생성(db-bootstrap)은 최초 1회만 하고, 이후 스키마 변경은 이 런북으로만 진행한다.

## 0. 원칙

| 원칙 | 이유 |
| --- | --- |
| **마이그레이션 먼저, 이미지 배포는 그다음** | 새 코드가 없는 컬럼을 조회하면 500. 반대로 옛 코드는 새 컬럼이 있어도 동작한다 |
| **이전 코드와 호환되게 작성 (expand → contract)** | 마이그레이션과 롤아웃 사이, 롤백 시 옛 파드가 같은 DB를 쓴다 |
| 컬럼·테이블 **추가**는 한 번에 | NULL 허용 또는 기본값이 있으면 옛 코드에 영향 없음 |
| **삭제·이름 변경·NOT NULL 전환**은 두 번에 나눔 | 1차: 코드가 더 이상 쓰지 않게 배포 → 2차: 다음 배포에서 DB에서 제거 |
| 마스터 계정은 Job 안에서만 | 앱 파드(ticket_app)는 DML 전용. DDL은 이 Job만 실행 |
| 자동 재시도 없음 (`backoffLimit: 0`) | 부분 적용된 상태에서 재실행하면 꼬임. 실패하면 사람이 판단 |

## 1. 사전 확인 (PR 단계)

CI가 막아 주는 것:
- `makemigrations --check`: 모델은 바꿨는데 마이그레이션 파일이 빠진 경우 실패
- `*/migrations/*.py` 변경 감지: 이미지 갱신 PR 자동 머지 차단 → 이 런북 완료 후 수동 승인

리뷰어(선웅)가 보는 것:
- [ ] 이전 코드와 호환되는가 (0번 표)
- [ ] 큰 테이블(`reservations`, `seats`, `payments`)에 잠금이 오래 걸리는 변경(인덱스 추가, 컬럼 타입 변경)이 있는가 → 있으면 트래픽 적은 시간에 실행
- [ ] `RunPython` 데이터 마이그레이션이 있으면 되돌리기(`reverse_code`)가 있는가

## 2. 스냅샷 (실행 직전, 필수)

```powershell
$TAG = "<새 이미지 태그 앞 7자리>"
aws rds create-db-snapshot --region ap-northeast-2 --db-instance-identifier linkticket-dev-mariadb --db-snapshot-identifier "linkticket-dev-pre-migrate-$TAG"
aws rds wait db-snapshot-available --region ap-northeast-2 --db-snapshot-identifier "linkticket-dev-pre-migrate-$TAG"
```
- 실패 시 되돌리는 최후 수단. 복원 절차는 `runbook-rds-backup-restore.md`
- 수동 스냅샷은 자동 삭제되지 않는다. 확인이 끝나면 7일 뒤 삭제

## 3. plan → apply

`dbMigrate.enabled`는 기본 `false`라 Argo CD는 이 Job을 만들지 않는다. 필요할 때만 이 파일을 렌더해서 직접 적용한다.

```powershell
cd "C:\Users\401-19\Desktop\3차프로젝트\git"
$CHART = "linkticket-app-eks/helm/linkticket"
$IMG = "<새 이미지 태그 전체 SHA>"
$TAG = $IMG.Substring(0,7)

# 3-1. plan: 적용될 마이그레이션 목록만 출력 (DB 변경 없음)
helm template linkticket $CHART -n linkticket -f "$CHART/values-dev.yaml" -s templates/job-db-migrate.yaml `
  --set dbMigrate.enabled=true --set dbMigrate.mode=plan --set-string dbMigrate.runId="$TAG-plan" --set-string image.tag=$IMG | kubectl apply -f -
kubectl -n linkticket wait --for=condition=complete job/linkticket-db-migrate-$TAG-plan --timeout=120s
kubectl -n linkticket logs job/linkticket-db-migrate-$TAG-plan
```
- 출력이 PR에서 예상한 마이그레이션과 같은지 확인. `No planned migration operations.`면 적용할 게 없다
- 다르면 중단하고 원인 확인 (다른 PR의 마이그레이션이 섞였는지)

```powershell
# 3-2. apply
helm template linkticket $CHART -n linkticket -f "$CHART/values-dev.yaml" -s templates/job-db-migrate.yaml `
  --set dbMigrate.enabled=true --set dbMigrate.mode=apply --set-string dbMigrate.runId=$TAG --set-string image.tag=$IMG | kubectl apply -f -
kubectl -n linkticket wait --for=condition=complete job/linkticket-db-migrate-$TAG --timeout=600s
kubectl -n linkticket logs job/linkticket-db-migrate-$TAG | Out-File -Encoding utf8 "docs/evidence/migrate_$TAG.txt"
```
- 로그에 `Applying <앱>.<번호>... OK`가 plan의 목록과 같은 순서로 나와야 한다
- 태그는 `--set-string`으로 넘긴다. `12e4567` 같은 태그를 `--set`으로 넘기면 숫자로 해석돼 이름이 깨진다
- `image.tag`는 **새 이미지**여야 한다. 옛 이미지로 돌리면 새 마이그레이션 파일이 없어서 아무것도 적용되지 않는다

## 4. 확인 → 이미지 배포

새 이미지 기준으로 남은 마이그레이션이 없는지 plan을 한 번 더 돌린다.
```powershell
helm template linkticket $CHART -n linkticket -f "$CHART/values-dev.yaml" -s templates/job-db-migrate.yaml `
  --set dbMigrate.enabled=true --set dbMigrate.mode=plan --set-string dbMigrate.runId="$TAG-verify" --set-string image.tag=$IMG | kubectl apply -f -
kubectl -n linkticket wait --for=condition=complete job/linkticket-db-migrate-$TAG-verify --timeout=120s
kubectl -n linkticket logs job/linkticket-db-migrate-$TAG-verify
```
- `No planned migration operations.`가 나오면 완료
- 성민님께 "마이그레이션 완료, 이미지 PR 승인 가능" 전달 → 이미지 갱신 PR 머지 → Auto Sync 롤아웃
- 롤아웃 후 스모크 테스트(`collect-evidence.ps1 -Stage app`, `-Stage ingress`)

## 5. 실패했을 때

| 상황 | 조치 |
| --- | --- |
| plan 단계에서 Job 실패 | DB 변경 없음. 로그로 원인 확인(접속·시크릿·NetworkPolicy) |
| apply 중 실패, MariaDB는 DDL이 트랜잭션이 아님 | **재실행하지 말 것**. `showmigrations`로 어디까지 적용됐는지 확인 → 수동 정리 또는 2번 스냅샷 복원 |
| apply 성공, 새 이미지에서 오류 | 이미지만 이전 태그로 되돌림(values-dev `image.tag`). expand 방식이면 옛 코드가 새 스키마에서 동작 |
| 되돌려야 하는 마이그레이션 | `python manage.py migrate <앱> <이전 번호>`를 같은 Job 방식으로 실행 (reverse 가능한 경우만) |
| Job이 3306 연결 타임아웃 | NetworkPolicy가 `component=db-bootstrap` 라벨에만 3306을 허용. 라벨 확인 |

```powershell
# 어디까지 적용됐는지 (DB 변경 없음)
@'
from django.core.management import call_command
call_command("showmigrations", "--list")
'@ | kubectl -n linkticket exec -i deploy/linkticket-booking -- python manage.py shell
```

## 6. 정리

```powershell
kubectl -n linkticket delete job -l linkticket.io/job=db-migrate   # ttl 24h로 자동 삭제되지만 바로 지워도 됨
```
- 마스터 시크릿은 Job 파드에만 주입되고 파드 종료와 함께 사라진다. 로그에 비밀번호는 출력되지 않는다

## 부록: values.yaml에 추가할 기본값

```yaml
# DB 마이그레이션 Job (수동 실행 전용, docs/runbook-db-migration.md)
dbMigrate:
  enabled: false          # Argo CD 렌더에는 절대 포함하지 않는다. helm template --set 으로만 켠다
  mode: plan              # plan | apply
  runId: ""               # Job 이름 접미사 (이미지 태그 앞 7자리)
  activeDeadlineSeconds: 900
```
