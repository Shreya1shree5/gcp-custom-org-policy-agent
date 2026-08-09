resource "google_org_policy_custom_constraint" "generated" {
  name           = "custom.vmInstanceNoPublicIp"
  parent         = "organizations/${var.org_id}"
  display_name   = "Disable public IP addresses on Compute Engine VM instances"
  description    = "Blocks creation or modification of Compute Engine VM instances that have public external IP addresses configured on any network interface."
  condition      = "has(resource.networkInterfaces) && resource.networkInterfaces.exists(net, has(net.accessConfigs) && net.accessConfigs.size() > 0)"
  action_type    = "DENY"
  method_types   = ["CREATE", "UPDATE"]
  resource_types = ["compute.googleapis.com/Instance"]
}

resource "google_org_policy_policy" "generated" {
  name   = "organizations/${var.org_id}/policies/custom.vmInstanceNoPublicIp"
  parent = "organizations/${var.org_id}"

  spec {
    rules {
      enforce = "TRUE"
    }
  }

  depends_on = [google_org_policy_custom_constraint.generated]
}
