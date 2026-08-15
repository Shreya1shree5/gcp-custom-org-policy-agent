# test_fixtures.tf - generated to validate custom.pubsubTopicRequireKmsKey
#
# Both examples' underlying field values (compliant_fixture_json /
# noncompliant_fixture_json in the generator's response) were evaluated
# against the CEL condition above with a real interpreter before this file
# was written. The HCL below is a human-readable rendering of those same
# examples - double check it actually matches the validated fixture shape
# before merging; Terraform attribute names and the API's CEL field paths
# don't always spell identically (e.g. require_ssl vs requireSsl).

resource "google_pubsub_topic" "compliant" {
  name         = "compliant-topic"
  kms_key_name = "projects/my-project/locations/us-central1/keyRings/my-keyring/cryptoKeys/my-key"
}

resource "google_pubsub_topic" "noncompliant" {
  name = "noncompliant-topic"
}
