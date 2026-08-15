terraform {
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 5.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

resource "google_project_service" "run" {
  service            = "run.googleapis.com"
  disable_on_destroy = false
}

resource "google_project_service" "aiplatform" {
  service            = "aiplatform.googleapis.com"
  disable_on_destroy = false
}

resource "google_project_service" "artifactregistry" {
  service            = "artifactregistry.googleapis.com"
  disable_on_destroy = false
}

resource "google_project_service" "cloudasset" {
  service            = "cloudasset.googleapis.com"
  disable_on_destroy = false
}

resource "google_artifact_registry_repository" "generator_agent" {
  location      = var.region
  repository_id = "custom-org-policy-agent"
  format        = "DOCKER"
  depends_on    = [google_project_service.artifactregistry]
}

resource "google_service_account" "generator_agent" {
  account_id   = "custom-org-policy-agent"
  display_name = "Custom Org Policy Generator runtime service account"
}

resource "google_project_iam_member" "vertex_user" {
  project = var.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.generator_agent.email}"
}

# For POST /impact-analysis (asset_inventory.py) - read-only visibility into
# what already exists, scoped to this project since most accounts won't have
# a real GCP Organization to grant org-level roles/cloudasset.viewer on. If
# you do have Organization access and want org-wide impact analysis instead
# of just this project, grant roles/cloudasset.viewer at the org level via
# `gcloud organizations add-iam-policy-binding` instead of here.
resource "google_project_iam_member" "asset_viewer" {
  project = var.project_id
  role    = "roles/cloudasset.viewer"
  member  = "serviceAccount:${google_service_account.generator_agent.email}"
}

resource "google_cloud_run_v2_service" "generator_agent" {
  name     = var.service_name
  location = var.region

  template {
    service_account = google_service_account.generator_agent.email
    # Default (300s) doesn't leave much room for main.py's Gemini quota
    # backoff (GEMINI_MAX_RETRIES/GEMINI_BACKOFF_BASE_SECONDS) across a
    # multi-call tool-use loop plus validation retries. Cloud Run v2 allows
    # up to 3600s; 540s is a middle ground, not a guarantee every worst-case
    # retry sequence fits - see that constant's comment in main.py.
    timeout = "540s"

    containers {
      image = var.image

      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "GCP_LOCATION"
        value = var.vertex_location
      }
      env {
        name  = "GENERATE_TOKEN"
        value = var.generate_token
      }
    }
  }

  depends_on = [google_project_service.run, google_project_service.aiplatform]
}

# MVP ONLY: allows unauthenticated calls, relying on the app-level
# X-Generate-Token check for access control. Harden this before any real use
# - restrict roles/run.invoker to a specific principal (e.g. the same
# Workload Identity Federation-bound identity the calling workflow uses) and
# drop the shared-secret check entirely. See README "Hardening" section.
resource "google_cloud_run_v2_service_iam_member" "invoker" {
  name     = google_cloud_run_v2_service.generator_agent.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}
