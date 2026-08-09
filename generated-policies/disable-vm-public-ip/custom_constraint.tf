resource "google_org_policy_custom_constraint" "generated" {
  name           = "custom.disableVmPublicIp"
  parent         = "organizations/${var.org_id}"
  display_name   = "Disable public IP on VM instances"
  description    = "Prevents Compute Engine VM instances from being created or updated with external public IP addresses on any network interface."
  condition      = "resource.networkInterfaces.exists(net, (has(net.accessConfigs) && net.accessConfigs.size() > 0) || (has(net.ipv6AccessConfigs) && net.ipv6AccessConfigs.size() > 0))"
  action_type    = "DENY"
  method_types   = ["CREATE", "UPDATE"]
  resource_types = ["compute.googleapis.com/Instance"]
}

resource "google_org_policy_policy" "generated" {
  name   = "organizations/${var.org_id}/policies/custom.disableVmPublicIp"
  parent = "organizations/${var.org_id}"

  spec {
    rules {
      enforce = "TRUE"
    }
  }

  depends_on = [google_org_policy_custom_constraint.generated]
}
