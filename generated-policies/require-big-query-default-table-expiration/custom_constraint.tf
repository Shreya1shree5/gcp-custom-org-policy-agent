resource "google_org_policy_custom_constraint" "generated" {
  name           = "custom.requireBigQueryDefaultTableExpiration"
  parent         = "organizations/${var.org_id}"
  display_name   = "Require default table expiration on BigQuery datasets"
  description    = "Requires all BigQuery datasets to specify a default table expiration time by denying creation or update requests where defaultTableExpirationMs is omitted or less than or equal to zero."
  condition      = "!has(resource.defaultTableExpirationMs) || int(resource.defaultTableExpirationMs) <= 0"
  action_type    = "DENY"
  method_types   = ["CREATE", "UPDATE"]
  resource_types = ["bigquery.googleapis.com/Dataset"]
}

resource "google_org_policy_policy" "generated" {
  name   = "organizations/${var.org_id}/policies/custom.requireBigQueryDefaultTableExpiration"
  parent = "organizations/${var.org_id}"

  spec {
    rules {
      enforce = "TRUE"
    }
  }

  depends_on = [google_org_policy_custom_constraint.generated]
}
