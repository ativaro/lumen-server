{{- define "lumen.labels" -}}
app.kubernetes.io/name: lumen-server
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: lumen-server-{{ .Chart.Version }}
{{- end -}}

{{- define "lumen.placement" -}}
nodeSelector:
  {{- toYaml .Values.nodeSelector | nindent 2 }}
{{- with .Values.tolerations }}
tolerations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.affinity }}
affinity:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{- define "lumen.selector" -}}
app.kubernetes.io/name: lumen-server
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "lumen.security" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: [ALL]
{{- end -}}

{{- define "lumen.env" -}}
- name: LUMEN_DATABASE_URL
  value: {{ printf "postgresql://lumen@%s-db:5432/lumen" .Release.Name | quote }}
- name: PGPASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ include "lumen.secretName" . | quote }}
      key: LUMEN_DB_PASSWORD
      {{- if .bootstrap }}
      optional: true
      {{- end }}
- name: LUMEN_SECRET_KEY
  valueFrom:
    secretKeyRef:
      name: {{ include "lumen.secretName" . | quote }}
      key: LUMEN_SECRET_KEY
      {{- if .bootstrap }}
      optional: true
      {{- end }}
- name: LUMEN_SETUP_TOKEN
  valueFrom:
    secretKeyRef:
      name: {{ include "lumen.secretName" . | quote }}
      key: LUMEN_SETUP_TOKEN
      {{- if .bootstrap }}
      optional: true
      {{- end }}
- name: LUMEN_DATA
  value: /data
- name: LUMEN_ORIGIN
  value: {{ .Values.server.origin | quote }}
{{- if .Values.diagnostics.enabled }}
- name: LUMEN_DIAGNOSTICS_ORIGIN
  value: {{ .Values.diagnostics.origin | quote }}
{{- end }}
{{- with .Values.server.previewOrigin }}
- name: LUMEN_CODE_PREVIEW_ORIGIN
  value: {{ . | quote }}
{{- end }}
- name: LUMEN_COOKIE_SECURE
  {{- if kindIs "bool" .Values.server.cookieSecure }}
  value: {{ .Values.server.cookieSecure | quote }}
  {{- else }}
  value: {{ eq (urlParse .Values.server.origin).scheme "https" | quote }}
  {{- end }}
- name: LUMEN_GUIDED_SETUP
  value: "1"
- name: LUMEN_SERVICE_KEY_FILE
  value: /service-keys/key
- name: LUMEN_REST_URL
  value: {{ printf "http://%s-backups:8000" .Release.Name | quote }}
- name: LUMEN_VAULT_CONNECTOR_URL
  value: http://127.0.0.1:8090
- name: LUMEN_COMPOSE_SCRATCH
  value: /compose-scratch/private
- name: FORWARDED_ALLOW_IPS
  value: 127.0.0.1
{{- /* An installation that set it through extraEnv keeps its own value; the name never appears twice. */ -}}
{{- $own := false }}
{{- range .Values.extraEnv }}{{- if eq .name "LUMEN_JOB_CONCURRENCY" }}{{- $own = true }}{{- end }}{{- end }}
{{- if and .Values.jobConcurrency (not $own) }}
- name: LUMEN_JOB_CONCURRENCY
  value: {{ .Values.jobConcurrency | quote }}
{{- end }}
{{- with .Values.extraEnv }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{- define "lumen.updaterEnv" -}}
# Where Lumen asks the update service, and the folder on the data volume where it leaves word that Lumen holds new work.
- name: LUMEN_UPDATER_SOCKET
  value: /data/server-updates/control.sock
- name: LUMEN_UPDATER_ADDRESS
  value: {{ printf "%s-updater:8097" .Release.Name | quote }}
- name: LUMEN_UPDATER_TOKEN
  valueFrom:
    secretKeyRef:
      name: {{ required "updater.existingSecret is required" .Values.updater.existingSecret | quote }}
      key: token
{{- end -}}

{{- define "lumen.secretName" -}}
{{- default (printf "%s-secret" .Release.Name) .Values.secrets.existingSecret -}}
{{- end -}}
