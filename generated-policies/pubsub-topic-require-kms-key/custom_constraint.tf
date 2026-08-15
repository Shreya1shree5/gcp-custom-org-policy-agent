resource "google_org_policy_custom_constraint" "generated" {
  name           = "custom.pubsubTopicRequireKmsKey"
  parent         = "organizations/${var.org_id}"
  display_name   = "Require KMS Encryption for Pub/Sub Topics"
  description    = "Requires all Pub/Sub topics to be configured with a customer-managed encryption key (kmsKeyName)."
  condition      = "!has(resource.kmsKeyName) || resource.kmsKeyName == \"\""
  action_type    = "DENY"
  method_types   = ["CREATE", "UPDATE"]
  resource_types = ["pubsub.googleapis.com/Topic"]
}

resource "google_org_policy_policy" "generated" {
  name   = "organizations/${var.org_id}/policies/custom.pubsubTopicRequireKmsKey"
  parent = "organizations/${var.org_id}"

  spec {
    rules {
      enforce = "TRUE"
    }
  }

  depends_on = [google_org_policy_custom_constraint.generated]
}
