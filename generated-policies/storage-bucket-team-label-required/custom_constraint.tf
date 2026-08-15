resource "google_org_policy_custom_constraint" "generated" {
  name           = "custom.storageBucketTeamLabelRequired"
  parent         = "organizations/${var.org_id}"
  display_name   = "Require team label on Cloud Storage buckets"
  description    = "Requires all Cloud Storage buckets to have a 'team' label set upon creation or update."
  condition      = "!has(resource.labels) || !('team' in resource.labels)"
  action_type    = "DENY"
  method_types   = ["CREATE", "UPDATE"]
  resource_types = ["storage.googleapis.com/Bucket"]
}

resource "google_org_policy_policy" "generated" {
  name   = "organizations/${var.org_id}/policies/custom.storageBucketTeamLabelRequired"
  parent = "organizations/${var.org_id}"

  spec {
    rules {
      enforce = "TRUE"
    }
  }

  depends_on = [google_org_policy_custom_constraint.generated]
}
