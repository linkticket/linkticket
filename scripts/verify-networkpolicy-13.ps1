$ErrorActionPreference = "Continue"
$evidenceDir = "docs/evidence/2026-12-01_eks"
New-Item -ItemType Directory -Force -Path $evidenceDir | Out-Null
$outFile = "$evidenceDir/networkpolicy-13cases-verification.txt"

$results = New-Object System.Collections.Generic.List[string]
$results.Add("================================================================================")
$results.Add("LINKTICKET 3차 EKS - 6.3절 VPC CNI NetworkPolicy 13개 케이스 실증 결과")
$results.Add("실행 시각: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss K')")
$results.Add("================================================================================")
$results.Add("")

$results.Add("[0] 적용된 NetworkPolicy 목록 (namespace: linkticket)")
$results.Add((kubectl get networkpolicy -n linkticket -o wide | Out-String).Trim())
$results.Add("")

$mainPod = (kubectl get pods -n linkticket -l app=main --field-selector=status.phase=Running -o jsonpath="{.items[0].metadata.name}")
if (-not $mainPod) { $mainPod = (kubectl get pods -n linkticket -l app=main-service --field-selector=status.phase=Running -o jsonpath="{.items[0].metadata.name}") }
$bookingPod = (kubectl get pods -n linkticket -l app=booking --field-selector=status.phase=Running -o jsonpath="{.items[0].metadata.name}")
if (-not $bookingPod) { $bookingPod = (kubectl get pods -n linkticket -l app=booking-service --field-selector=status.phase=Running -o jsonpath="{.items[0].metadata.name}") }

$bookingPodIP = (kubectl get pod -n linkticket $bookingPod -o jsonpath="{.status.podIP}")
$mainPodIP = (kubectl get pod -n linkticket $mainPod -o jsonpath="{.status.podIP}")

$rdsHost = (aws rds describe-db-instances --region ap-northeast-2 --query "DBInstances[0].Endpoint.Address" --output text)
$redisHost = (aws elasticache describe-cache-clusters --region ap-northeast-2 --show-cache-node-info --query "CacheClusters[0].CacheNodes[0].Endpoint.Address" --output text)
$albDns = (kubectl get ingress -n linkticket -o jsonpath="{.items[0].status.loadBalancer.ingress[0].hostname}")

$results.Add("대상 파드 및 엔드포인트:")
$results.Add("- mainPod: $mainPod ($mainPodIP)")
$results.Add("- bookingPod: $bookingPod ($bookingPodIP)")
$results.Add("- RDS: ${rdsHost}:3306")
$results.Add("- Redis: ${redisHost}:6379")
$results.Add("- ALB: http://${albDns}")
$results.Add("")

Write-Host "임시 프로브 파드 준비 중..." -ForegroundColor Cyan
kubectl run netpol-probe-mon -n monitoring --image=busybox:1.36 --restart=Never --command -- sleep 600 2>$null | Out-Null
kubectl run netpol-probe-ext -n default --image=busybox:1.36 --restart=Never --command -- sleep 600 2>$null | Out-Null
kubectl run netpol-probe-db -n linkticket --labels="app=db-bootstrap" --image=busybox:1.36 --restart=Never --command -- sleep 600 2>$null | Out-Null
kubectl run netpol-probe-quar -n linkticket --labels="app=quarantined,security.linkticket.io/quarantine=true" --image=python:3.11-slim --restart=Never --command -- sleep 600 2>$null | Out-Null

kubectl wait --for=condition=Ready pod/netpol-probe-mon -n monitoring --timeout=60s | Out-Null
kubectl wait --for=condition=Ready pod/netpol-probe-ext -n default --timeout=60s | Out-Null
kubectl wait --for=condition=Ready pod/netpol-probe-db -n linkticket --timeout=60s | Out-Null
kubectl wait --for=condition=Ready pod/netpol-probe-quar -n linkticket --timeout=60s | Out-Null
Start-Sleep -Seconds 3

function Test-TcpConnect {
    param([string]$Ns, [string]$Pod, [string]$HostAddr, [int]$Port)
    $cmd = "import socket; s=socket.socket(); s.settimeout(3); s.connect(('$HostAddr',$Port)); print('CONNECTED'); s.close()"
    $out = kubectl exec -n $Ns $Pod -- python3 -c $cmd 2>&1 | Out-String
    if ($out -match "CONNECTED") { return "ALLOW" }
    return "DENY"
}

function Test-BusyboxNc {
    param([string]$Ns, [string]$Pod, [string]$HostAddr, [int]$Port)
    $out = kubectl exec -n $Ns $Pod -- sh -c "nc -zv -w 3 $HostAddr $Port && echo CONNECTED" 2>&1 | Out-String
    if ($out -match "CONNECTED") { return "ALLOW" }
    return "DENY"
}

$summary = New-Object System.Collections.Generic.List[string]
$summary.Add("================================================================================")
$summary.Add("6.3절 NetworkPolicy 13개 케이스 검증 요약표")
$summary.Add("--------------------------------------------------------------------------------")
$summary.Add(("{0,-3} | {1,-26} | {2,-24} | {3,-6} | {4,-6} | {5}" -f "#", "출발지", "목적지:포트", "기대", "실측", "판정"))
$summary.Add("--------------------------------------------------------------------------------")

function Record-Result {
    param([int]$Num, [string]$Src, [string]$Dst, [string]$Expected, [string]$Actual, [string]$Detail)
    $verdict = if ($Expected -eq $Actual) { "PASS" } else { "FAIL" }
    $line = "{0,-3} | {1,-26} | {2,-24} | {3,-6} | {4,-6} | {5}" -f $Num, $Src, $Dst, $Expected, $Actual, $verdict
    Write-Host $line -ForegroundColor $(if ($verdict -eq "PASS") { "Green" } else { "Red" })
    $summary.Add($line)
    $results.Add("[Case #$Num] $Src -> $Dst | 기대: $Expected | 실측: $Actual | 판정: $verdict")
    if ($Detail) { $results.Add("  상세: $Detail") }
}

# 1~11
$r1 = Test-TcpConnect -Ns "linkticket" -Pod $bookingPod -HostAddr $redisHost -Port 6379
Record-Result 1 "booking 파드" "Redis :6379" "ALLOW" $r1 "${redisHost}:6379"

$r2 = Test-TcpConnect -Ns "linkticket" -Pod $mainPod -HostAddr $redisHost -Port 6379
Record-Result 2 "main 파드" "Redis :6379" "DENY" $r2 "${redisHost}:6379"

$r3a = Test-TcpConnect -Ns "linkticket" -Pod $bookingPod -HostAddr $rdsHost -Port 3306
$r3b = Test-TcpConnect -Ns "linkticket" -Pod $mainPod -HostAddr $rdsHost -Port 3306
$r3 = if ($r3a -eq "ALLOW" -and $r3b -eq "ALLOW") { "ALLOW" } else { "DENY" }
Record-Result 3 "booking·main 파드" "RDS :3306" "ALLOW" $r3 "booking=$r3a, main=$r3b (${rdsHost}:3306)"

$dnsOut = kubectl exec -n linkticket $bookingPod -- python3 -c "import socket; print(socket.gethostbyname('kubernetes.default.svc.cluster.local'))" 2>&1 | Out-String
$r4 = if ($dnsOut -match "\b(?:10|172)\.\d+\.\d+\.\d+\b") { "ALLOW" } else { "DENY" }
Record-Result 4 "모든 앱 파드" "kube-dns :53" "ALLOW" $r4 "DNS 조회 결과: $($dnsOut.Trim())"

try {
    $albResp = Invoke-WebRequest -Uri "http://$albDns/health" -TimeoutSec 5 -UseBasicParsing
    $r5 = if ($albResp.StatusCode -eq 200) { "ALLOW" } else { "DENY" }
    $r5Detail = "HTTP $($albResp.StatusCode) (http://$albDns/health)"
} catch {
    $r5 = "DENY"
    $r5Detail = $_.Exception.Message
}
Record-Result 5 "ALB (퍼블릭 서브넷)" "main/booking :8000" "ALLOW" $r5 $r5Detail

$r6 = Test-BusyboxNc -Ns "monitoring" -Pod "netpol-probe-mon" -HostAddr $bookingPodIP -Port 9102
Record-Result 6 "monitoring 네임스페이스" "앱 파드 :9102" "ALLOW" $r6 "${bookingPodIP}:9102"

$promIp = (kubectl get svc -n monitoring -o jsonpath="{.items[0].spec.clusterIP}")
$r7 = Test-TcpConnect -Ns "linkticket" -Pod $bookingPod -HostAddr $promIp -Port 9090
Record-Result 7 "booking 파드" "monitoring NS :9090" "DENY" $r7 "${promIp}:9090"

$argoIp = (kubectl get svc -n argocd argocd-server -o jsonpath="{.spec.clusterIP}")
$r8 = Test-TcpConnect -Ns "linkticket" -Pod $bookingPod -HostAddr $argoIp -Port 80
Record-Result 8 "booking 파드" "argocd NS :80" "DENY" $r8 "${argoIp}:80"

$r9 = Test-BusyboxNc -Ns "default" -Pod "netpol-probe-ext" -HostAddr $bookingPodIP -Port 8000
Record-Result 9 "타 NS(default) 파드" "앱 파드 :8000" "DENY" $r9 "${bookingPodIP}:8000"

$r10 = Test-TcpConnect -Ns "linkticket" -Pod $bookingPod -HostAddr "1.1.1.1" -Port 443
Record-Result 10 "앱 파드" "외부 인터넷 (1.1.1.1:443)" "DENY" $r10 "1.1.1.1:443"

$r11 = Test-TcpConnect -Ns "linkticket" -Pod $bookingPod -HostAddr "169.254.169.254" -Port 80
Record-Result 11 "앱 파드" "IMDS 169.254.169.254:80" "DENY" $r11 "169.254.169.254:80"

# 12: quarantine 라벨 파드 -> 내부(booking:8000) & 외부(1.1.1.1:443) Egress + monitoring Ingress 전면 차단 확인
$quarIP = (kubectl get pod -n linkticket netpol-probe-quar -o jsonpath="{.status.podIP}")
$r12a = Test-TcpConnect -Ns "linkticket" -Pod "netpol-probe-quar" -HostAddr $bookingPodIP -Port 8000
$r12b = Test-TcpConnect -Ns "linkticket" -Pod "netpol-probe-quar" -HostAddr "1.1.1.1" -Port 443
$r12c = Test-BusyboxNc -Ns "monitoring" -Pod "netpol-probe-mon" -HostAddr $quarIP -Port 8000
$r12 = if ($r12a -eq "DENY" -and $r12b -eq "DENY" -and $r12c -eq "DENY") { "DENY" } else { "ALLOW" }
Record-Result 12 "quarantine 라벨 파드" "전체 통신(Egress/Ingress)" "DENY" $r12 "egress_pod=$r12a, egress_ext=$r12b, ingress_mon=$r12c"

# 13: db-bootstrap Job 파드 -> RDS 3306 (ALLOW)
$out13 = kubectl exec -n linkticket netpol-probe-db -- nc -z -w 3 $rdsHost 3306 2>&1; $r13 = if ($LASTEXITCODE -eq 0) { "ALLOW" } else { "DENY" }
Record-Result 13 "db-bootstrap Job 파드" "RDS :3306" "ALLOW" $r13 "${rdsHost}:3306"

$summary.Add("================================================================================")

Write-Host "임시 프로브 파드 정리 중..." -ForegroundColor Cyan
kubectl delete pod netpol-probe-mon -n monitoring --ignore-not-found --wait=false | Out-Null
kubectl delete pod netpol-probe-ext -n default --ignore-not-found --wait=false | Out-Null
kubectl delete pod netpol-probe-db -n linkticket --ignore-not-found --wait=false | Out-Null
kubectl delete pod netpol-probe-quar -n linkticket --ignore-not-found --wait=false | Out-Null

$finalOutput = ($summary + "" + $results) -join "`r`n"
$finalOutput | Set-Content -Encoding UTF8 $outFile
Write-Host "`n증적 저장 완료: $outFile" -ForegroundColor Yellow

