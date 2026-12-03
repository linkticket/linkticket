# 계획서(v6.4) 대비 구현 변경 사항

- 기준 문서: `LINKTICKET_3차_EKS_구축계획서_v6.4.docx`
- 작성: 선웅 (플랫폼 패키징 & 데이터 보안) · 기준일 2026-12-03
- 목적: 구현·실증 과정에서 계획서와 달라진 결정을 한곳에 모은다. 계획서 본문은 수정하지 않았으며, 각 항목에 계획서의 해당 위치를 적었다. 동결(12/09) 전 최종 보고서 작성 시 이 문서를 근거로 반영한다.

## 요약

| # | 항목 | 계획 (v6.4) | 변경·실측 | 근거 |
|---|---|---|---|---|
| 1 | 미디어 저장소 (6.5 #3 갱신) | 동작 확인 후 EFS 전환 (변경 가능) | EFS 전환 확정 | 증적 38 |
| 2 | RDS 복원 전환 | Secrets Manager 엔드포인트 갱신 → ESO 동기화 → 롤링 재시작 | `kubectl set env DB_HOST` 전환 | 증적 35~36 |
| 3 | RPO | ≤ 5분 | 평균 5.1분, 최대 7.5분 | 증적 39, 45 |
| 4 | RDS Proxy | db.t3.medium 또는 Proxy | 보류 | 12/01 결정 |
| 5 | DB 연결 한도 | max_connections 약 340의 70% | 기본값 152 → 파라미터 그룹 300 | 11/26, 증적 49 |
| 6 | HPA 상한·용량 | booking 3 → 30~50파드 | booking 16, main 10 | 11/26~12/02 |
| 7 | WAF 운영 | SQLi 100% 차단 / 오탐 0건 | 관리형 규칙 Count 운영, 오탐 0건 검증 | 증적 42~44 |
| 8 | HTTPS | (명시 없음) | `linkticket.woong.click` + ACM, dev HSTS 비활성 | 증적 46 |
| 9 | **SOAR 격리 방식** | 라벨 분리 + quarantine NetworkPolicy로 통신 완벽 격리 | **증거 수집 → 격리 파드 삭제** | 증적 47, 52, 53 |

## 상세

### 1. 미디어 저장소 EFS 전환 확정 (계획서 6.5 #3 갱신)

- 계획: 파드별 임시 저장(emptyDir)으로 시작하고 동작 확인 후 EFS 전환(변경 가능)
- 결과: EFS 전환 확정. 서로 다른 노드의 main 파드 간 RWX 읽기·쓰기, uid/gid 10001, 전송 TLS 검증(11/30). 데이터 KMS 키 암호화, AWS Backup 대상 포함(11/27)
- 추가 반영: 새 노드에서 EFS CSI 에이전트 준비 전 파드가 배치되면 FailedMount → Karpenter NodePool에 `efs.csi.aws.com/agent-not-ready:NoExecute` startup taint (태환, 12/02)

### 2. RDS 복원 후 앱 전환 방식

- 계획 (제4막): 복원 인스턴스 엔드포인트를 Secrets Manager에 갱신 → External Secrets 동기화 → 파드 롤링 재시작
- 변경: `kubectl set env deploy/... DB_HOST=<복원 엔드포인트>`로 전환(`env`가 `envFrom`보다 우선), 원복은 `DB_HOST-`
- 이유: 시크릿을 조회·수정하지 않고 전환할 수 있고, 원복이 즉시 가능하다. 운영 시크릿을 건드리지 않아 데이터 보안 원칙에 맞다
- 실측: RTO 9.2분 (복원 8.6분 + 전환 0.6분, 목표 ≤ 30분). 런북 `docs/runbook-rds-backup-restore.md` 반영
- 계획서 수정 위치: 제4막 "고가용성 자가 치유" 괄호 문단

### 3. RPO 실측

- 계획 (측정 지표 '복구' 행): RPO ≤ 5분 (PITR)
- 실측: PITR 복원 가능 시각 지연 15회 측정 — 최소 2.4분 / 평균 5.1분 / 최대 7.5분 (5분 단위 톱니). 11/30 1회 측정은 8.2분
- 원인: RDS 트랜잭션 로그 업로드 주기(약 5분)
- 결론: 목표는 평균 수준에서 충족, 최악의 경우 약 8분. 운영 개선안은 Multi-AZ·Aurora
- 계획서 수정 위치: 측정 지표 표 '복구 — RDS RTO / RPO' 행, 제4막 문단

### 4. RDS Proxy 보류

- 계획 (2단계 일정): "RDS(db.t3.medium 또는 Proxy)"
- 결정: 보류 (멘토 피드백으로 프록시 계층 검토 후, 12/01)
- 이유: Single-AZ 구성이라 장애 조치 시간 단축 효과가 제한적이고, ACM CA 번들·시크릿 형식·런북이 함께 바뀌어 동결(12/09) 전 일정 부담. RDS Proxy는 RTO(장애 조치) 개선 수단이지 RPO 개선 수단이 아니다
- 계획서 수정 위치: 7장 2단계 [선웅] 항목

### 5. DB 연결 한도

- 계획 (측정 전제): booking 50파드 × worker 3 + main 5파드 × worker 3 = 165 연결, db.t3.medium max_connections "약 340"의 70% 이내
- 실측: MariaDB 기본 max_connections는 메모리/24MB = **152**로, 165 연결을 받을 수 없었다(11/26)
- 변경: 파라미터 그룹 `max_connections = 300` (재부팅 없이 적용). 300 × 70% = 210 ≥ 165. 앱 계정 `MAX_USER_CONNECTIONS 200` 유지
- 실측 연결: 최대 87 (11/26 300rps), 75 (12/02 5,000VU, 25%). 연결 수 = 파드 수 × gunicorn worker 3과 정확히 일치. DB CPU 최대 38.5%로 병목 아님
- 계획서 수정 위치: "측정 전제, 산정 근거" 상자의 DB 연결 수 산정

### 6. HPA 상한·용량

- 계획: booking-service HPA 3 → 30~50파드
- 변경: booking requests 500m·maxReplicas 16 (11/26 지속 부하 오류 0 실측 조정), main requests 500m·maxReplicas 10 (12/02), main topologySpread hostname `DoNotSchedule` (11/30)
- 이유: 계정 On-Demand vCPU 한도와 NodePool cpu 32 한도. 12/02 5,000VU에서 NodePool 한도·노드 파드 수 한도에 도달했으나 NodePool 확장은 비용 문제로 제외
- 대신: 병목인 main CPU를 줄이기 위해 main 카탈로그·공지 읽기 마이크로캐시(EKS 5초)와 카탈로그 N+1 제거를 배포(12/03, 증적 50). 좌석 목록은 정합성 때문에 캐시하지 않음
- 계획서 수정 위치: 1장 '선택적 MSA' 문단, 7장 HPA 언급

### 7. WAF 운영

- 계획 (측정 지표 '보안' 행): SQLi 100% 차단 / 정상 요청 오탐 0건
- 현재: 관리형 규칙(Common·KnownBadInputs·SQLi·RateLimitPerIP)은 Count 운영, 테스트 헤더 규칙만 Block. 로깅은 BLOCK만 보관
- 검증: 테스트 구간에만 로깅 필터를 BLOCK·ALLOW·COUNT 보관으로 바꾸고 백업으로 복구 → 정상 요청 663건 중 COUNT 매칭 0건, 양성 대조 SQLi 1건만 탐지 (12/01)
- 남은 것: BLOCK 전환은 RateLimitPerIP의 k6 단일 IP 예외를 먼저 정한 뒤 협의 (성민)
- 계획서 수정 위치: 측정 지표 표 'WAF SQLi 차단 / 오탐' 행

### 8. HTTPS

- 도메인 `linkticket.woong.click`(2차 호스팅 영역 재사용) + ACM 인증서, HTTP 301 → HTTPS, TLS 1.2, 쿠키 Secure (12/01)
- dev는 HSTS 비활성, 운영 전환 시 활성화 항목
- 재구축 때마다 Route 53 CNAME을 새 ALB 주소로 갱신해야 하므로 재구축 절차(≤ 45분)에 포함

### 9. SOAR 격리 방식 (가장 큰 변경)

- 계획 (제3막, 측정 지표 '자율 방어', 6.3절 12번 케이스): 증거 수집 → 라벨 분리 및 quarantine NetworkPolicy 적용으로 30초 이내 통신 완벽 격리 → ReplicaSet 정상 파드 대체(≤ 60초)
- 실측 (12/02): 탐지(시스템 콜 → Talon 수신) 0.014초, 격리 라벨 적용 0.104초, 대체 파드 Ready 3초로 시간 지표는 모두 달성. 그러나 격리 파드에서 DB 3306 연결·DNS 응답이 계속됨(정상 파드 대조군 포함 검증)
- 원인 (12/02~03, 태환님 eBPF 맵·에이전트 로그 확인): VPC CNI 정책 에이전트(aws-network-policy-agent v1.4.0)는 파드 라벨이 아니라 **파드 이름 접두사**(`linkticket-booking-<RS해시>@네임스페이스`)를 식별자로 쓰고 그 단위로 eBPF 맵을 만든다. NetworkPolicy는 합집합이라, 같은 식별자의 정상 파드 허용 규칙이 격리 파드에도 적용된다. 같은 노드의 정상 파드를 옮기면 일시적으로 차단되지만, 다음 리컨실(12/03 05:56)에서 다시 주입됐다. 격리 파드의 ownerReferences는 비어 있었으므로 RS 소속 해제로는 해결되지 않는다. 업그레이드로 해결되지 않는 구조적 특성이다
- 결정 (SOAR 표준):
  - 기본: 증거 수집(S3) → 격리 파드 삭제 → Deployment가 정상 파드로 교체
  - 포렌식 보존이 필요할 때: RS 이름 접두사를 쓰지 않는 다른 이름의 독립 파드로 분리(ownerReferences 없음), 차단은 주기적으로 재검증
  - 제외: 라벨만 바꾸는 격리, cordon + 동일 RS 파드 이전 (리컨실 한 번에 풀림)
- 지표 재정의 제안: 'MTTC(탐지 → 격리 완료)'를 '탐지 → 격리 파드 삭제(또는 독립 파드 분리) 완료'로, 6.3절 12번 케이스 검증은 정상 파드 대조군을 두고 시간 경과(리컨실 이후) 후 재검증까지 포함
- 계획서 수정 위치: 제3막 SOAR 문단, 측정 지표 표 '자율 방어' 행, 6.3절 12번 케이스, 7장 5단계 SOAR 항목
- 관련 문서: 트러블슈팅 35, 증적 `2026-12-02_eks/47_*`, `2026-12-03_eks/52_*`, `53_*`
