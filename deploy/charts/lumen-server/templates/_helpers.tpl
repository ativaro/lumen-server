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
      name: {{ .Values.secrets.existingSecret | quote }}
      key: LUMEN_DB_PASSWORD
- name: LUMEN_SECRET_KEY
  valueFrom:
    secretKeyRef:
      name: {{ .Values.secrets.existingSecret | quote }}
      key: LUMEN_SECRET_KEY
- name: LUMEN_SETUP_TOKEN
  valueFrom:
    secretKeyRef:
      name: {{ .Values.secrets.existingSecret | quote }}
      key: LUMEN_SETUP_TOKEN
- name: LUMEN_DATA
  value: /data
- name: LUMEN_ORIGIN
  value: {{ .Values.server.origin | quote }}
{{- with .Values.server.previewOrigin }}
- name: LUMEN_CODE_PREVIEW_ORIGIN
  value: {{ . | quote }}
{{- end }}
- name: LUMEN_COOKIE_SECURE
  value: {{ .Values.server.cookieSecure | quote }}
- name: LUMEN_GUIDED_SETUP
  value: "1"
- name: LUMEN_SERVICE_KEY_FILE
  value: /service-keys/key
- name: LUMEN_REST_URL
  value: {{ printf "http://%s-backups:8000" .Release.Name | quote }}
- name: LUMEN_VAULT_CONNECTOR_URL
  value: http://127.0.0.1:8000
- name: FORWARDED_ALLOW_IPS
  value: 127.0.0.1
{{- with .Values.extraEnv }}
{{ toYaml . }}
{{- end }}
{{- end -}}
