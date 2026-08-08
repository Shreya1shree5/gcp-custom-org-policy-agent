variable "project_id" {
  type        = string
  description = "GCP project ID to deploy the generator agent into"
}

variable "region" {
  type        = string
  default     = "us-central1"
  description = "Where the Cloud Run service itself runs"
}

variable "vertex_location" {
  type        = string
  default     = "global"
  description = "Vertex AI location to call for model inference. Independent of `region` above - see gcp-iac-review-agent's README for why some Gemini model versions are only served from the global endpoint."
}

variable "service_name" {
  type    = string
  default = "custom-org-policy-agent"
}

variable "image" {
  type        = string
  description = "Full Artifact Registry image URI, e.g. us-central1-docker.pkg.dev/PROJECT_ID/custom-org-policy-agent/app:latest"
}

variable "generate_token" {
  type        = string
  sensitive   = true
  description = "Shared secret the caller must send as the X-Generate-Token header"
}
