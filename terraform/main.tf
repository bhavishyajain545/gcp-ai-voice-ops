# Voice ops on the shared ai-platform cluster: the two speech APIs, their IAM for the pod's Kubernetes service account
# (Workload Identity, granted directly to the KSA principal: no Google service account, no key), and the voice SLO in
# Cloud Monitoring (a log-based distribution of time-to-first-audio, an alert when p95 breaches the target).
terraform {
  required_version = ">= 1.6"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 6.30, < 8"
    }
  }
}

provider "google" {
  project               = var.project_id
  region                = var.region
  user_project_override = true
  billing_project       = var.project_id
}

variable "project_id" { type = string }
variable "region" {
  type    = string
  default = "us-central1"
}
variable "domain" { type = string }
variable "github_repo" { type = string }
variable "namespace" {
  type    = string
  default = "voice"
}
variable "slo_ttfa_ms" {
  type    = number
  default = 3000
}

data "google_project" "this" {}

resource "google_project_service" "apis" {
  for_each           = toset(["speech.googleapis.com", "texttospeech.googleapis.com"])
  service            = each.value
  disable_on_destroy = false
}

locals {
  ksa = "principal://iam.googleapis.com/projects/${data.google_project.this.number}/locations/global/workloadIdentityPools/${var.project_id}.svc.id.goog/subject/ns/${var.namespace}/sa/voice"
}

# Speech-to-Text v2 needs speech.client; Text-to-Speech checks only that the caller may consume the project's services.
resource "google_project_iam_member" "voice" {
  for_each   = toset(["roles/speech.client", "roles/serviceusage.serviceUsageConsumer"])
  project    = var.project_id
  role       = each.value
  member     = local.ksa
  depends_on = [google_project_service.apis]
}

# Every turn logs {"event": "voice_turn", "ttfa_ms": …}; this turns those lines into a latency distribution.
resource "google_logging_metric" "ttfa" {
  name        = "voice/ttfa_ms"
  description = "Voice ops: time from releasing push-to-talk to the first audio byte of the answer"
  filter      = "resource.type=\"k8s_container\" AND resource.labels.namespace_name=\"${var.namespace}\" AND jsonPayload.event=\"voice_turn\" AND jsonPayload.ttfa_ms>0"
  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "DISTRIBUTION"
    unit        = "ms"
    labels {
      key        = "source"
      value_type = "STRING"
    }
  }
  value_extractor = "EXTRACT(jsonPayload.ttfa_ms)"
  label_extractors = {
    source = "EXTRACT(jsonPayload.source)"
  }
  bucket_options {
    exponential_buckets {
      num_finite_buckets = 24
      growth_factor      = 1.25
      scale              = 250
    }
  }
}

resource "google_monitoring_alert_policy" "ttfa" {
  display_name = "voice-ops: p95 time to first audio above ${var.slo_ttfa_ms} ms"
  combiner     = "OR"
  conditions {
    display_name = "p95 TTFA > ${var.slo_ttfa_ms} ms for 15 min"
    condition_threshold {
      filter          = "resource.type=\"k8s_container\" AND metric.type=\"logging.googleapis.com/user/${google_logging_metric.ttfa.name}\""
      comparison      = "COMPARISON_GT"
      threshold_value = var.slo_ttfa_ms
      duration        = "900s"
      aggregations {
        alignment_period     = "300s"
        per_series_aligner   = "ALIGN_DELTA"
        cross_series_reducer = "REDUCE_PERCENTILE_95"
      }
      trigger { count = 1 }
    }
  }
  documentation {
    content   = "Voice turns are slow. Open https://voice.${var.domain}: the waterfall shows which stage (STT final, LLM, tools, TTS first audio) grew. Runbook: REBUILD.md in ${var.github_repo}."
    mime_type = "text/markdown"
  }
}

output "ttfa_metric" { value = "logging.googleapis.com/user/${google_logging_metric.ttfa.name}" }
