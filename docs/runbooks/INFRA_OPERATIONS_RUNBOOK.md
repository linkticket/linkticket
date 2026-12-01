# LINKTICKET 3차 EKS 인프라 운영 및 장애 복구 Runbook

- 작성자: 김태환 (클라우드 인프라 & 네트워크 보안 엔지니어)
- 대상 환경: linkticket-dev-eks (ap-northeast-2, Terraform 4계층 모듈 구조)
- 관련 문서: LINKTICKET_3차_EKS_구축계획서_v6.4 (3절, 4절 3·4막, 6.2~6.4절)

---

## 1. 야간 Down / 아침 Up 비용 방어 운영 절차 (6.4절)

$200 AWS 크레딧 한도 방어를 위해 영속 데이터 계층(VPC·서브넷·RDS·ElastiCache·EFS·S3 State)은 유지하고, 컴퓨팅·엣지 리소스만 야간에 정리한다. 순서를 어기면 Terraform 외부에서 생성된 ALB/EC2/ENI가 남아 destroy가 실패하거나 과금이 누수되므로 반드시 아래 순서를 준수한다.

### 1.1 야간 Down 절차 (업무 종료 시)
1. Argo CD 앱 및 Ingress 삭제로 ALB 정리
   - kubectl delete ingress --all -n linkticket
   - kubectl delete application --all -n argocd
   - aws elbv2 describe-load-balancers --region ap-northeast-2 --query "LoadBalancers[*].LoadBalancerName"
2. Karpenter NodePool 삭제 및 스팟/온디맨드 노드 회수 확인
   - kubectl delete nodepool --all
   - kubectl delete ec2nodeclass --all
   - kubectl get nodes -l karpenter.sh/nodepool
3. EKS 애드온 및 클러스터 계층 terraform destroy
   - Set-Location D:\linkticket\terraform\linkticket-eks\environments\dev\addons; terraform destroy -auto-approve
   - Set-Location D:\linkticket\terraform\linkticket-eks\environments\dev\eks; terraform destroy -auto-approve
4. NAT Gateway 비활성화 (enable_nat = false)
   - Set-Location D:\linkticket\terraform\linkticket-eks\environments\dev\network; terraform apply -var="enable_nat=false" -auto-approve
5. RDS 인스턴스 중지 (ElastiCache는 Stop 미지원으로 최소 사양 유지)
   - aws rds stop-db-instance --region ap-northeast-2 --db-instance-identifier <DB_INSTANCE_ID>

### 1.2 아침 Up 및 재구축 절차 (목표 RTO <= 45분, 6.2절)
1. RDS 인스턴스 기동
   - aws rds start-db-instance --region ap-northeast-2 --db-instance-identifier <DB_INSTANCE_ID>
   - aws rds wait db-instance-available --region ap-northeast-2 --db-instance-identifier <DB_INSTANCE_ID>
2. 네트워크 NAT 활성화 및 EKS 클러스터·애드온 순차 배포
   - Set-Location D:\linkticket\terraform\linkticket-eks\environments\dev\network; terraform apply -var="enable_nat=true" -auto-approve
   - Set-Location D:\linkticket\terraform\linkticket-eks\environments\dev\eks; terraform apply -auto-approve
   - aws eks update-kubeconfig --region ap-northeast-2 --name linkticket-dev-eks
   - Set-Location D:\linkticket\terraform\linkticket-eks\environments\dev\addons; terraform apply -auto-approve
3. VPC CNI NetworkPolicy 적용 및 클러스터 상태 확인
   - Set-Location D:\linkticket; kubectl apply -f platform/network-policy.yaml
   - kubectl get nodes; kubectl get pods -A

---

## 2. 네트워크 경계 보안 및 런타임 격리 대응 절차 (4절 3막 · 6.3절)

### 2.1 VPC CNI NetworkPolicy 13개 케이스 검증
- 정책 파일: platform/network-policy.yaml
  - default-deny-all: linkticket 네임스페이스 전체 Ingress/Egress 기본 차단
  - allow-common-egress: kube-dns:53만 허용 (외부 인터넷 0.0.0.0/0 및 IMDS 169.254.169.254 전면 차단)
  - main-service-policy: ALB/booking -> 8000, booking 8000 / RDS 3306 / EFS(10.0.16.0/22, 10.0.20.0/22) 2049 허용
  - booking-service-policy: ALB/main -> 8000, RDS 3306 / Redis 6379 허용
  - allow-prometheus-metrics: monitoring 네임스페이스 -> 9102/TCP 메트릭 스크래핑 허용
  - db-bootstrap-policy: app=db-bootstrap -> RDS 3306 허용
  - quarantine-deny-all: security.linkticket.io/quarantine=true 파드 전체 통신 차단
- 자동 검증 실행 및 증적 저장:
  - powershell -ExecutionPolicy Bypass -File scripts/verify-networkpolicy-13.ps1

### 2.2 침해 의심 파드 수동 격리 및 정상 복구 절차 (SOAR Fallback)
1. 격리 라벨 부여 및 서비스 엔드포인트 분리 (즉시 통신 차단)
   - kubectl label pod <의심_파드명> -n linkticket security.linkticket.io/quarantine=true app=quarantined --overwrite
2. 격리 상태 검증 (9102 메트릭 및 외부 통신 차단 확인)
   - powershell -ExecutionPolicy Bypass -File scripts/verify-quarantine-9102.ps1
3. 증거 확보 후 침해 파드 종료 및 ReplicaSet 자동 재생성 확인
   - kubectl describe pod <의심_파드명> -n linkticket > quarantine_describe.txt
   - kubectl logs <의심_파드명> -n linkticket --all-containers > quarantine_logs.txt
   - kubectl delete pod <의심_파드명> -n linkticket

---

## 3. 장애 복구 절차 (4절 4막 · 6.2절)

### 3.1 워커 노드 중단 및 단일 AZ NAT 장애 트레이드오프 대응
- 워커 노드 장애: PDB(minAvailable)와 Topology Spread Constraints에 의해 가용 파드가 유지되며, Karpenter가 90초 이내에 타 AZ Spot/On-Demand 노드를 신규 프로비저닝해 파드를 재배치한다.
- 단일 AZ NAT 장애 시 제약 및 우회: 비용 한도($200) 준수를 위해 NAT Gateway를 단일 AZ에 배치했으므로 해당 AZ 장애 시 외부 이미지 Pull 등 외부 Egress가 제한된다. 장애 지속 시 terraform/linkticket-eks/environments/dev/network에서 서브넷 라우팅 테이블의 NAT 대상 또는 신규 NAT를 정상 AZ로 전환한다.

### 3.2 AWS Backup RDS PITR 복원 및 엔드포인트 전환 절차 (목표 RTO <= 30분 / RPO <= 5분)
1. AWS Backup 또는 RDS PITR로 특정 시점 복원 인스턴스 생성
   - aws rds restore-db-instance-to-point-in-time --region ap-northeast-2 --source-db-instance-identifier <원본_DB_ID> --target-db-instance-identifier <복원_DB_ID> --use-latest-restorable-time --db-subnet-group-name linkticket-dev-db-subnet-group --vpc-security-group-ids sg-098fa5ff55eb37968
   - aws rds wait db-instance-available --region ap-northeast-2 --db-instance-identifier <복원_DB_ID>
2. 신규 RDS 엔드포인트 조회 및 AWS Secrets Manager 갱신
   - aws rds describe-db-instances --region ap-northeast-2 --db-instance-identifier <복원_DB_ID> --query "DBInstances[0].Endpoint.Address" --output text
   - AWS Secrets Manager의 DB_HOST 값을 신규 엔드포인트로 업데이트
3. External Secrets 강제 동기화 및 애플리케이션 파드 롤링 재시작
   - kubectl annotate externalsecret --all -n linkticket force-sync=manual --overwrite
   - kubectl rollout restart deployment -n linkticket; kubectl rollout status deployment -n linkticket

4. **Route 53 CNAME 레코드를 신규 ALB 주소로 갱신 (linkticket.woong.click)**
   - $ZONE = "Z078599116I0V0Q4G9IH"
   - $ALB = kubectl -n linkticket get ingress linkticket -o jsonpath="{.status.loadBalancer.ingress[0].hostname}"
   - $chg = @{ Changes = @(@{ Action = "UPSERT"; ResourceRecordSet = @{ Name = "linkticket.woong.click"; Type = "CNAME"; TTL = 60; ResourceRecords = @(@{ Value = $ALB }) } }) }
   - $tmp = "$env:TEMP\r53-alb.json"; $chg | ConvertTo-Json -Depth 10 -Compress | Set-Content -Encoding ascii $tmp
   - aws route53 change-resource-record-sets --hosted-zone-id $ZONE --change-batch file://$tmp --query "ChangeInfo.Status"; Remove-Item $tmp
