# test_fixtures.tf - generated to validate custom.requireBigQueryDefaultTableExpiration
#
# Both examples' underlying field values (compliant_fixture_json /
# noncompliant_fixture_json in the generator's response) were evaluated
# against the CEL condition above with a real interpreter before this file
# was written. The HCL below is a human-readable rendering of those same
# examples - double check it actually matches the validated fixture shape
# before merging; Terraform attribute names and the API's CEL field paths
# don't always spell identically (e.g. require_ssl vs requireSsl).

resource "google_bigquery_dataset" "compliant" {
  dataset_id                  = "compliant_dataset"
  friendly_name               = "Compliant Dataset"
  description                 = "BigQuery dataset with default table expiration configured"
  location                    = "US"
  default_table_expiration_ms = 360000000
}

resource "google_bigquery_dataset" "noncompliant" {
  dataset_id    = "noncompliant_dataset"
  friendly_name = "Noncompliant Dataset"
  description   = "BigQuery dataset without default table expiration"
  location      = "US"
}
