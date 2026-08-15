# test_fixtures.tf - generated to validate custom.storageBucketTeamLabelRequired
#
# Both examples' underlying field values (compliant_fixture_json /
# noncompliant_fixture_json in the generator's response) were evaluated
# against the CEL condition above with a real interpreter before this file
# was written. The HCL below is a human-readable rendering of those same
# examples - double check it actually matches the validated fixture shape
# before merging; Terraform attribute names and the API's CEL field paths
# don't always spell identically (e.g. require_ssl vs requireSsl).

resource "google_storage_bucket" "compliant" {
  name     = "my-compliant-bucket"
  location = "US"

  labels = {
    team = "devops"
  }
}

resource "google_storage_bucket" "noncompliant" {
  name     = "my-noncompliant-bucket"
  location = "US"

  labels = {
    environment = "prod"
  }
}
