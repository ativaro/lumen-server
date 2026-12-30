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
{{- with .Values.updater.existingSecret }}
- name: LUMEN_UPDATER_TOKEN
  valueFrom:
    secretKeyRef:
      name: {{ . | quote }}
      key: token
{{- end }}
{{- end -}}

{{- define "lumen.secretName" -}}
{{- default (printf "%s-secret" .Release.Name) .Values.secrets.existingSecret -}}
{{- end -}}

{{- define "lumen.updaterEnabled" -}}
{{- if or .Values.updater.enabled (and (eq .Values.updater.enabled nil) (.Files.Get "installed-release.json")) }}true{{ end -}}
{{- end -}}

{{/* Read each workload once per rendering, including when the new values disable the service. */}}
{{- define "lumen.runningImages" -}}
{{- $images := dict -}}
{{- $app := lookup "apps/v1" "StatefulSet" .Namespace (printf "%s-app" .Name) -}}
{{- if hasKey (dig "metadata" "annotations" (dict) $app) "org.lumen.busy" -}}
  {{- fail "Wait for the current Lumen operation to finish, then run helm upgrade again." -}}
{{- end -}}
{{- $service := lookup "apps/v1" "Deployment" .Namespace (printf "%s-updater" .Name) -}}
{{- if $service -}}
  {{- $db := lookup "apps/v1" "StatefulSet" .Namespace (printf "%s-db" .Name) -}}
  {{- $backups := lookup "apps/v1" "Deployment" .Namespace (printf "%s-backups" .Name) -}}
  {{- range $part := list (list $app (dict "api" "api" "web" "web" "code-runtime" "code"))
      (list $db (dict "postgres" "database")) (list $backups (dict "rest-server" "backups"))
      (list $service (dict "updater" "updater")) -}}
    {{- range $container := dig "spec" "template" "spec" "containers" (list) (first $part) -}}
      {{- with index (last $part) $container.name -}}
        {{- $_ := set $images . $container.image -}}
      {{- end -}}
    {{- end -}}
  {{- end -}}
{{- end -}}
{{- $_ := set . "lumenRunningImages" $images -}}
{{- end -}}

{{- define "lumen.image" -}}
{{- $root := index . 0 -}}
{{- $role := index . 1 -}}
{{- $values := $root.Values -}}
{{- $explicit := ternary $values.updater.image (index $values.images $role) (eq $role "updater") -}}
{{- $defaults := dict "api" "lumen-server-api:local" "web" "lumen-server-web:local" "code" "lumen-code-runtime:local"
    "database" "postgres:18.7-bookworm@sha256:1757c628698dd1ca67ff7a5fc386bfd91040afc62a45484c346c788b0cbe5402"
    "backups" "lumen-rest-server:local" "updater" "lumen-server-updater:local" -}}
{{- $image := index $defaults $role -}}
{{- with $root.Files.Get "installed-release.json" -}}
  {{- $release := (mustFromJson .).payload | b64dec | mustFromJson -}}
  {{- $key := index (dict "code" "code_runtime" "database" "db" "backups" "rest") $role | default $role -}}
  {{- $image = required (printf "Missing release image %s" $key) (index $release.images $key) -}}
{{- end -}}
{{- if $root.Release.IsUpgrade -}}
  {{- if not (hasKey $root.Release "lumenRunningImages") -}}
    {{- include "lumen.runningImages" $root.Release -}}
  {{- end -}}
  {{- /* A running image stays, as an update may have installed it. The service accepts releases from its own
         registry only, so one from elsewhere gives way; with no registry named there is nothing to compare. */ -}}
  {{- $source := $root.Files.Get "update-source.json" | default "{}" | mustFromJson -}}
  {{- $registry := default $source.registry $values.updater.registry -}}
  {{- with index $root.Release.lumenRunningImages $role -}}
    {{- if or (not $registry) (hasPrefix (printf "%s/" $registry) .) -}}
      {{- $image = . -}}
    {{- end -}}
  {{- end -}}
{{- end -}}
{{- default $image $explicit -}}
{{- end -}}
