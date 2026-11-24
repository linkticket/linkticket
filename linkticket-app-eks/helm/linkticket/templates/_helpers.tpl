{{/* 이름 */}}
{{- define "linkticket.fullname" -}}
{{- default .Release.Name .Values.fullnameOverride | trunc 40 | trimSuffix "-" -}}
{{- end -}}

{{/* 공통 라벨. 사용: include "linkticket.labels" (dict "root" $ "component" "booking") */}}
{{- define "linkticket.labels" -}}
app.kubernetes.io/name: linkticket
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/part-of: {{ .root.Values.partOf }}
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version }}
{{- with .component }}
app: {{ . }}
app.kubernetes.io/component: {{ . }}
{{- end }}
{{- end -}}

{{/* 셀렉터 라벨. app=main|booking 은 NetworkPolicy(6.3절)에서도 쓰므로 바꾸지 말 것 */}}
{{- define "linkticket.selectorLabels" -}}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app: {{ .component }}
{{- end -}}

{{/* 이미지 (latest 금지) */}}
{{- define "linkticket.image" -}}
{{- $tag := toString .Values.image.tag -}}
{{- if or (eq $tag "") (eq $tag "latest") -}}
{{- fail "image.tag must be set to an immutable tag (latest is not allowed)" -}}
{{- end -}}
{{- printf "%s:%s" .Values.image.repository $tag -}}
{{- end -}}

{{- define "linkticket.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{/* Redis 접속이 필요한 컴포넌트인지: booking 이거나 세션을 Redis에 저장할 때 */}}
{{- define "linkticket.needsRedis" -}}
{{- if or .c.useRedis (eq (toString .root.Values.config.SESSION_BACKEND) "redis") -}}true{{- end -}}
{{- end -}}
