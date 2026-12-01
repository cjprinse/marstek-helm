{{/* Chart name. */}}
{{- define "marstek.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/* Release-scoped base name. */}}
{{- define "marstek.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else if contains (include "marstek.name" .) .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name (include "marstek.name" .) | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}

{{/*
Name of a component's resources.
Usage: include "marstek.componentName" (dict "root" $ "component" "astrameter")
*/}}
{{- define "marstek.componentName" -}}
{{- printf "%s-%s" (include "marstek.fullname" .root) .component | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/* Selector labels. Usage: dict "root" $ "component" "x" */}}
{{- define "marstek.selectorLabels" -}}
app.kubernetes.io/name: {{ include "marstek.name" .root }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{/* Common labels. Usage: dict "root" $ "component" "x" */}}
{{- define "marstek.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{ include "marstek.selectorLabels" . }}
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
app.kubernetes.io/part-of: {{ include "marstek.name" .root }}
{{- with .root.Values.commonLabels }}
{{ toYaml . }}
{{- end }}
{{- end }}

{{/* Container image reference. Usage: include "marstek.image" .Values.x.image */}}
{{- define "marstek.image" -}}
{{- printf "%s:%s" .repository (toString .tag) }}
{{- end }}

{{/*
Pod-level scheduling and security fields shared by all components.
Usage: include "marstek.podCommon" (dict "root" $ "cfg" .Values.x)
*/}}
{{- define "marstek.podCommon" -}}
{{- with .root.Values.imagePullSecrets }}
imagePullSecrets:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .cfg.podSecurityContext }}
securityContext:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .cfg.nodeSelector }}
nodeSelector:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .cfg.tolerations }}
tolerations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .cfg.affinity }}
affinity:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end }}

{{/*
Container-level fields shared by all components (image, resources, security).
Usage: include "marstek.containerCommon" .Values.x
*/}}
{{- define "marstek.containerCommon" -}}
image: {{ include "marstek.image" .image | quote }}
imagePullPolicy: {{ .image.pullPolicy }}
{{- with .securityContext }}
securityContext:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .resources }}
resources:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end }}

{{/* Pod template annotations. Usage: include "marstek.podAnnotations" .Values.x */}}
{{- define "marstek.podAnnotations" -}}
{{- with .podAnnotations }}
annotations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end }}

{{/*
PersistentVolumeClaim, rendered only when persistence is enabled and no
existing claim is given.
Usage: include "marstek.pvc" (dict "root" $ "component" "x" "name" "x-data" "p" .Values.x.persistence)
*/}}
{{- define "marstek.pvc" -}}
{{- if and (ne (toString .p.enabled) "false") (not .p.existingClaim) }}
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: {{ .name }}
  labels:
    {{- include "marstek.labels" (dict "root" .root "component" .component) | nindent 4 }}
spec:
  accessModes:
    {{- toYaml .p.accessModes | nindent 4 }}
  {{- with .p.storageClass }}
  storageClassName: {{ . | quote }}
  {{- end }}
  resources:
    requests:
      storage: {{ .p.size | quote }}
{{- end }}
{{- end }}

{{/*
Volume backed by a PVC (or an emptyDir when persistence is off).
Usage: include "marstek.pvcVolume" (dict "volume" "data" "name" "x-data" "p" .Values.x.persistence)
*/}}
{{- define "marstek.pvcVolume" -}}
- name: {{ .volume }}
  {{- if eq (toString .p.enabled) "false" }}
  emptyDir: {}
  {{- else }}
  persistentVolumeClaim:
    claimName: {{ default .name .p.existingClaim }}
  {{- end }}
{{- end }}

{{/*
LAN-facing Service fields (type, IP, traffic policy).
Usage: include "marstek.serviceSpec" .Values.x.service
*/}}
{{- define "marstek.serviceSpec" -}}
type: {{ .type }}
{{- if and (eq .type "LoadBalancer") .loadBalancerIP }}
loadBalancerIP: {{ .loadBalancerIP }}
{{- end }}
{{- if and (has .type (list "LoadBalancer" "NodePort")) .externalTrafficPolicy }}
externalTrafficPolicy: {{ .externalTrafficPolicy }}
{{- end }}
{{- end }}

{{/* Default MQTT broker URL for hm2mqtt. */}}
{{- define "marstek.mqttBrokerUrl" -}}
{{- if .Values.hm2mqtt.mqtt.brokerUrl }}
{{- .Values.hm2mqtt.mqtt.brokerUrl }}
{{- else if .Values.mosquitto.enabled }}
{{- printf "mqtt://%s:%v" (include "marstek.componentName" (dict "root" . "component" "mosquitto")) .Values.mosquitto.service.port }}
{{- else }}
{{- fail "hm2mqtt.mqtt.brokerUrl is required (or enable mosquitto)" }}
{{- end }}
{{- end }}

{{/*
Ingress for a component's HTTP port, rendered only when ingress.enabled.
Usage: include "marstek.ingress" (dict "root" $ "component" "x" "name" "x" "port" "http" "ingress" .Values.x.ingress)
*/}}
{{- define "marstek.ingress" -}}
{{- $name := .name }}
{{- $port := .port }}
{{- $ctx := dict "root" .root "component" .component }}
{{- with .ingress }}
{{- if .enabled }}
{{- if not .hosts }}
{{- fail (printf "%s: ingress.hosts must not be empty when ingress.enabled is true" $ctx.component) }}
{{- end }}
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: {{ $name }}
  labels:
    {{- include "marstek.labels" $ctx | nindent 4 }}
  {{- with .annotations }}
  annotations:
    {{- toYaml . | nindent 4 }}
  {{- end }}
spec:
  {{- with .className }}
  ingressClassName: {{ . }}
  {{- end }}
  {{- with .tls }}
  tls:
    {{- toYaml . | nindent 4 }}
  {{- end }}
  rules:
    {{- range .hosts }}
    - host: {{ .host | quote }}
      http:
        paths:
          {{- range (default (list (dict "path" "/")) .paths) }}
          - path: {{ default "/" .path }}
            pathType: {{ default "Prefix" .pathType }}
            backend:
              service:
                name: {{ $name }}
                port:
                  name: {{ $port }}
          {{- end }}
    {{- end }}
{{- end }}
{{- end }}
{{- end }}
