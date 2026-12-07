#!/bin/sh
# Sourced by the shared launcher after its local Docker checks.
for tool in kubectl helm; do
 command -v "$tool" >/dev/null 2>&1 || fail "$tool fehlt für die Kubernetes-Installation."
done
context=${context:-$(kubectl config current-context)}
[ -n "$context" ] || fail 'Einen vorhandenen Kubernetes-Kontext wählen.'
kube() { kubectl --context "$context" --namespace "$namespace" "$@"; }
printf 'Kubernetes-Kontext: %s · Namespace: %s\n' "$context" "$namespace"
case "$action" in
 status) kube get pods,pvc; exit;;
 logs) kube logs "statefulset/$name-app" --all-containers --tail=80; exit;;
 install) ;;
 *) fail 'Kubernetes unterstützt hier install, status und logs; Daten werden nicht automatisch gelöscht.';;
esac
kubectl --context "$context" cluster-info >/dev/null
[ -z "$values" ] || [ -f "$values" ] || fail 'Die Values-Datei fehlt.'
if [ -z "$registry" ]; then
 case "$context" in
  kind-*)
   command -v kind >/dev/null 2>&1 || fail 'kind fehlt zum Laden der selbst gebauten Images.'
   cluster=${context#kind-}
   kind get clusters | grep -Fx -- "$cluster" >/dev/null || fail 'Der gewählte lokale Kind-Cluster fehlt.';;
  *) fail 'Für diesen Cluster --registry HOST/PFAD angeben; dort werden die eigenen Images bereitgestellt.';;
 esac
else
 case "$registry" in *://*|*[!a-zA-Z0-9._:/-]*) fail 'Registry als HOST/PFAD ohne Protokoll angeben.';; esac
 registry=${registry%/}
fi
prepare_images
read_images
for role in api web code backups; do
 case "$role" in
  api) identity=$LUMEN_API_IMAGE;;
  web) identity=$LUMEN_WEB_IMAGE;;
  code) identity=$LUMEN_CODE_RUNTIME_IMAGE;;
  backups) identity=$LUMEN_REST_IMAGE;;
 esac
 tag=$identity
 if [ -n "$registry" ]; then tag="$registry/$identity"; engine tag "$identity" "$tag"; fi
 if [ -n "$registry" ]; then engine push "$tag"; else kind load docker-image "$tag" --name "$cluster"; fi
 case "$role" in api) api_image=$tag;; web) web_image=$tag;; code) code_image=$tag;; backups) backups_image=$tag;; esac
done
set -- upgrade --install "$name" "$source_root/deploy/charts/lumen-server" \
 --kube-context "$context" --namespace "$namespace" --create-namespace --wait --timeout 10m \
 --set-string "images.api=$api_image" --set-string "images.web=$web_image" --set-string "images.code=$code_image" \
 --set-string "images.backups=$backups_image"
if [ -n "$values" ]; then set -- "$@" --values "$values"; fi
if [ "$origin_given" = true ]; then
 case "$origin" in *[,\\\"]*) fail 'Eine reine Webadresse verwenden.';; esac
 set -- "$@" --set-string "server.origin=$origin"
 case "$origin" in https://*) set -- "$@" --set ingress.enabled=true;; esac
fi
helm "$@"
kube exec "$name-app-0" -c api -- /usr/local/bin/lumen-backend container-install preflight
helm test "$name" --kube-context "$context" --namespace "$namespace" --logs
origin=$(kube get statefulset "$name-app" -o 'jsonpath={.spec.template.spec.containers[?(@.name=="api")].env[?(@.name=="LUMEN_ORIGIN")].value}')
secret=$(kube get statefulset "$name-app" -o 'jsonpath={.spec.template.spec.containers[?(@.name=="api")].env[?(@.name=="LUMEN_SETUP_TOKEN")].valueFrom.secretKeyRef.name}')
token=$(kube get secret "$secret" -o 'jsonpath={.data.LUMEN_SETUP_TOKEN}' | base64 --decode | od -An -v -tx1 | tr -s ' ' '%' | tr -d '\n')
[ -n "$token" ] || fail 'Der Einrichtungscode konnte nicht gelesen werden.'
link="$origin/#setup=$token"
case "$origin" in
 http://localhost:*|http://127.0.0.1:*)
  port=${origin##*:}
  forward_log=$(mktemp)
  kube port-forward --address 127.0.0.1 "service/$name-web" "$port:80" >"$forward_log" 2>&1 &
  forward=$!
  trap 'kill "$forward" 2>/dev/null || true; rm -f -- "$forward_log"; cleanup' 0
  attempts=0
  until grep -q 'Forwarding from' "$forward_log"; do
   kill -0 "$forward" 2>/dev/null || { cat "$forward_log" >&2; fail 'Lokale Verbindung konnte nicht starten.'; }
   attempts=$((attempts+1))
   [ "$attempts" -lt 20 ] || fail 'Lokale Verbindung wird nicht bereit.'
   sleep 1
  done
  printf 'Lumen ist bereit. Privater Einrichtungslink: %s\n' "$link"
  open_link
  printf '%s\n' 'Strg+C beendet nur die lokale Verbindung; Lumen läuft im Cluster weiter.'
  wait "$forward";;
 *) printf 'Container sind bereit. Privater Einrichtungslink: %s\n' "$link"; open_link;;
esac
