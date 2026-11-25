<#
.SYNOPSIS
  EKS 배포 검증 증적 자동 수집 (배포 런북 단계별)

.DESCRIPTION
  런북 단계마다 kubectl/aws 출력을 UTF-8 텍스트로 docs/evidence/<날짜>_eks/ 에 저장한다.
  - 파일마다 수집 시각·명령을 머리말로 남긴다 (증적 신뢰성)
  - 시크릿 "값"은 절대 수집하지 않는다: Secret은 이름·타입만, Secrets Manager는 이름·KMS만
  - 같은 단계를 다시 실행하면 시각이 붙은 새 파일로 남는다 (덮어쓰지 않음)

.PARAMETER Stage
  precheck  : AWS 인증·RDS·Redis·ECR·시크릿 목록·kube 컨텍스트·노드·애드온
  sync      : ExternalSecret(linkticket, argocd)·Secret 목록·Argo CD Application
  job       : DB 초기화 Job 상태·로그 (max_connections 포함)
  app       : Deployment·Pod·HPA·PDB·Service·NetworkPolicy·경고 이벤트
  ingress   : Ingress·ALB 주소·/health·/ready 응답
  watch     : 부하 테스트 중 HPA·Pod CPU를 주기적으로 기록 (-Minutes, -Interval)
  all       : precheck → sync → job → app → ingress (watch 제외)

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\collect-evidence.ps1 -Stage precheck
  powershell -ExecutionPolicy Bypass -File .\scripts\collect-evidence.ps1 -Stage watch -Minutes 6 -Interval 15
#>
param(
  [ValidateSet('precheck', 'sync', 'job', 'app', 'ingress', 'watch', 'all')]
  [string]$Stage = 'all',
  [string]$OutDir = "docs/evidence/$(Get-Date -Format 'yyyy-MM-dd')_eks",
  [string]$Namespace = 'linkticket',
  [int]$Minutes = 6,
  [int]$Interval = 15
)

$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8   # kubectl·aws 출력(한글 포함)을 깨지지 않게 받기
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

if (-not $env:AWS_PROFILE) { $env:AWS_PROFILE = 'linkticket-c' }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

function Save-Evidence {
  param([string]$Name, [string[]]$Commands)
  $stamp = Get-Date -Format 'HHmmss'
  $path = Join-Path $OutDir "$Name`_$stamp.txt"
  $sb = New-Object System.Text.StringBuilder
  [void]$sb.AppendLine("# $Name")
  [void]$sb.AppendLine("# 수집 시각: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz')")
  [void]$sb.AppendLine("# kube context: $(kubectl config current-context 2>$null)")
  [void]$sb.AppendLine('')
  foreach ($cmd in $Commands) {
    [void]$sb.AppendLine("PS> $cmd")
    $out = Invoke-Expression "$cmd 2>&1" | Out-String
    [void]$sb.AppendLine($out.TrimEnd())
    [void]$sb.AppendLine('')
  }
  [System.IO.File]::WriteAllText((Resolve-Path -LiteralPath $OutDir).Path + "\$Name`_$stamp.txt", $sb.ToString(), $Utf8NoBom)
  Write-Host "  저장: $path"
}

function Stage-Precheck {
  Write-Host '[precheck] AWS·데이터 계층·클러스터 사전 상태'
  Save-Evidence '01_precheck_aws' @(
    'aws sts get-caller-identity --query "{Account:Account,Arn:Arn}"',
    'aws rds describe-db-instances --db-instance-identifier linkticket-dev-mariadb --query "DBInstances[0].{Status:DBInstanceStatus,Class:DBInstanceClass,Engine:EngineVersion,Encrypted:StorageEncrypted,DeletionProtection:DeletionProtection}"',
    'aws elasticache describe-replication-groups --replication-group-id linkticket-dev-redis --query "ReplicationGroups[0].{Status:Status,TLS:TransitEncryptionEnabled,AtRest:AtRestEncryptionEnabled,Auth:AuthTokenEnabled}"',
    'aws ecr describe-images --repository-name linkticket-app --query "imageDetails[].{Tags:imageTags[0],Pushed:imagePushedAt}" --output table',
    'aws secretsmanager list-secrets --filters Key=name,Values=linkticket/dev --query "SecretList[].{Name:Name,KMS:KmsKeyId}" --output table'
  )
  Save-Evidence '02_precheck_cluster' @(
    'kubectl config current-context',
    'kubectl get nodes -o wide -L karpenter.sh/nodepool,topology.kubernetes.io/zone',
    'kubectl get clustersecretstore',
    'kubectl -n kube-system get deploy',
    'kubectl get ns'
  )
}

function Stage-Sync {
  Write-Host '[sync] 시크릿 동기화·Argo CD'
  Save-Evidence '03_sync' @(
    "kubectl -n $Namespace get externalsecret",
    'kubectl -n argocd get externalsecret',
    # 값 없이 이름·타입·키 개수만
    "kubectl -n $Namespace get secret",
    'kubectl -n argocd get secret -l argocd.argoproj.io/secret-type=repository',
    'kubectl -n argocd get application linkticket-dev -o wide'
  )
}

function Stage-Job {
  Write-Host '[job] DB 초기화 Job'
  Save-Evidence '04_db_bootstrap_job' @(
    "kubectl -n $Namespace get job -o wide",
    "kubectl -n $Namespace logs job/linkticket-db-bootstrap --tail=200"
  )
}

function Stage-App {
  Write-Host '[app] 워크로드 상태'
  Save-Evidence '05_app' @(
    "kubectl -n $Namespace get deploy -o wide",
    "kubectl -n $Namespace get pods -o wide",
    "kubectl -n $Namespace get hpa",
    "kubectl -n $Namespace get pdb",
    "kubectl -n $Namespace get svc",
    "kubectl -n $Namespace get networkpolicy",
    "kubectl -n $Namespace get deploy linkticket-booking -o jsonpath=""{.spec.template.spec.containers[0].livenessProbe}""",
    "kubectl -n $Namespace get events --field-selector type=Warning --sort-by=.lastTimestamp"
  )
}

function Stage-Ingress {
  Write-Host '[ingress] ALB·헬스체크'
  $alb = kubectl -n $Namespace get ingress linkticket -o jsonpath="{.status.loadBalancer.ingress[0].hostname}" 2>$null
  $cmds = @("kubectl -n $Namespace get ingress -o wide")
  if ($alb) {
    $cmds += "curl.exe -s -w "" HTTP %{http_code} %{time_total}s`n"" http://$alb/health"
    $cmds += "curl.exe -s -w "" HTTP %{http_code} %{time_total}s`n"" http://$alb/ready"
  } else {
    Write-Host '  ALB 주소가 아직 없음 (Ingress ADDRESS 대기)'
  }
  Save-Evidence '06_ingress' $cmds
}

function Stage-Watch {
  Write-Host "[watch] $Minutes 분 동안 $Interval 초 간격으로 HPA·Pod CPU 기록 (Ctrl+C로 중단 가능)"
  $stamp = Get-Date -Format 'HHmmss'
  $path = Join-Path $OutDir "07_watch_hpa_$stamp.txt"
  $end = (Get-Date).AddMinutes($Minutes)
  $header = "# HPA·Pod CPU 관찰 ($Minutes 분, $Interval 초 간격)`r`n# 시작: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz')`r`n`r`n"
  [System.IO.File]::WriteAllText((Resolve-Path -LiteralPath $OutDir).Path + "\07_watch_hpa_$stamp.txt", $header, $Utf8NoBom)
  while ((Get-Date) -lt $end) {
    $block = "## $(Get-Date -Format 'HH:mm:ss')`r`n" +
      ((kubectl -n $Namespace get hpa 2>&1) | Out-String) +
      ((kubectl -n $Namespace top pods -l "app in (main,booking)" 2>&1) | Out-String) +
      "booking Ready: " + ((kubectl -n $Namespace get pods -l app=booking --no-headers 2>$null | Select-String ' 1/1 ').Count) + "`r`n`r`n"
    [System.IO.File]::AppendAllText((Resolve-Path -LiteralPath $OutDir).Path + "\07_watch_hpa_$stamp.txt", $block, $Utf8NoBom)
    Write-Host "  $(Get-Date -Format 'HH:mm:ss') 기록"
    Start-Sleep -Seconds $Interval
  }
  Write-Host "  저장: $path"
}

switch ($Stage) {
  'precheck' { Stage-Precheck }
  'sync'     { Stage-Sync }
  'job'      { Stage-Job }
  'app'      { Stage-App }
  'ingress'  { Stage-Ingress }
  'watch'    { Stage-Watch }
  'all'      { Stage-Precheck; Stage-Sync; Stage-Job; Stage-App; Stage-Ingress }
}
Write-Host "완료 → $OutDir (시크릿 값은 수집하지 않음. 커밋 전 파일을 한 번 훑어볼 것)"
