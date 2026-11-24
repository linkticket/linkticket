# LINKTICKET 3차 데이터 계층 (dev/data) - 담당: 선웅

태환 님 v2 골격(`bootstrap` / `dev/network` / `dev/eks`)에 **세 번째 State `dev/data`** 를 추가한다.
저장소에는 `terraform/` 아래 같은 경로로 합치면 된다.

```
terraform/
├── modules/data/              # RDS(MariaDB) · ElastiCache(Redis) · KMS · SG · Secrets
└── environments/dev/data/     # dev/data/terraform.tfstate (network 출력값만 참조)
sql/create_app_user.sql        # 앱 전용 최소 권한 계정 생성 (1회)
scripts/rds-power.sh           # 야간 RDS stop / 아침 start
```

## State 의존 관계
```
bootstrap ─▶ dev/network (영구) ─▶ dev/eks  (야간 destroy)
                              └─▶ dev/data (영구, eks를 참조하지 않음)
```
RDS·Redis SG는 클러스터 SG가 아닌 **EKS 서브넷 CIDR**로 열었다.
클러스터 SG는 야간 destroy 때 사라지고, Karpenter 노드는 다른 SG를 쓸 수 있기 때문이다.

## 적용
```bash
# 선행: dev/network apply 완료
cd terraform/environments/dev/data
terraform init
terraform fmt -recursive ../../../ && terraform validate
terraform plan -out tfplan      # RDS 생성 10~15분, ElastiCache 5~10분
terraform apply tfplan
terraform output
```

## 생성 결과
| 구분 | 내용 |
|---|---|
| RDS | MariaDB 10.11, db.t3.medium, Single-AZ(2a), gp3 20GB, KMS 암호화, TLS 강제, 백업 7일(PITR), 삭제 보호 |
| ElastiCache | Redis 7.1, cache.t3.micro 1노드, 전송 중 TLS + AUTH 토큰, 저장 시 KMS 암호화 |
| KMS | 데이터 계층 키 1개 (RDS·Redis·Secrets 공용) |
| SG | 3306 / 6379 ← Private EKS 서브넷 CIDR만 |
| Secrets | `linkticket/dev/db-app`, `linkticket/dev/redis`, `linkticket/dev/django` (+ RDS 관리 마스터 시크릿) |

## 계정 설계 (데이터 보안)
| 계정 | 용도 | 권한 | 시크릿 |
|---|---|---|---|
| `linkticket_admin` (마스터) | 마이그레이션 Job, 계정 관리 | 전체 | RDS 관리형(자동 교체) |
| `ticket_app` | main/booking 파드 | DML만, `REQUIRE SSL`, 동시 접속 200 상한 | `linkticket/dev/db-app` |

앱이 마스터 계정을 쓰지 않는 이유: RDS 관리형 마스터 비밀번호는 주기적으로 자동 교체되어 파드 연결이 끊기고,
침해 시 DDL 권한까지 넘어가기 때문이다. `ticket_app` 계정은 클러스터가 뜬 뒤 `sql/create_app_user.sql`로 1회 생성한다.

## 적용 후 확인 (6.2절 근거 자료로 캡처)
```sql
SHOW VARIABLES LIKE 'max_connections';          -- 6.2절 Connection 산정 근거
SHOW VARIABLES LIKE 'require_secure_transport';  -- ON
SHOW GRANTS FOR 'ticket_app'@'%';
```
```bash
aws rds describe-db-instances --db-instance-identifier linkticket-dev-mariadb \
  --query 'DBInstances[0].[StorageEncrypted,MultiAZ,BackupRetentionPeriod,DeletionProtection]'
aws elasticache describe-replication-groups --replication-group-id linkticket-dev-redis \
  --query 'ReplicationGroups[0].[TransitEncryptionEnabled,AtRestEncryptionEnabled,AuthTokenEnabled]'
```

## 다른 팀원에게 넘길 값 (`terraform output`)
| 받는 사람 | 값 | 용도 |
|---|---|---|
| 태환 | `app_secret_arns`, `data_kms_key_arn` | External Secrets IRSA 정책 (secretsmanager:GetSecretValue + kms:Decrypt) |
| 태환·수빈 | `private_db_subnet_cidrs`, `private_cache_subnet_cidrs` (network 출력) | NetworkPolicy ipBlock (6.3절 1~3번) |
| 성민 | `app_secret_names` | Helm values의 ExternalSecret remoteRef |
| 전원 | `rds_identifier` | 야간 `scripts/rds-power.sh stop` |

## 주의
- `random_password`(앱 DB 비밀번호·Redis AUTH·Django 키)는 tfstate에 저장된다. State 버킷 접근은 팀원 IAM으로 제한한다.
- RDS는 `prevent_destroy` + `deletion_protection`이 걸려 있다. 정말 지워야 하면 두 설정을 먼저 해제한다.
- 중지된 RDS는 7일 뒤 자동으로 다시 시작된다. 중지 중에도 스토리지 요금은 나온다.
- Performance Insights는 기본 off(`db_performance_insights`). 연결 수는 CloudWatch `DatabaseConnections` 지표로 측정한다.
- 이 코드는 로컬에서 `terraform validate`를 돌리지 못한 상태로 전달된다. 첫 `plan` 결과를 꼭 확인할 것.
