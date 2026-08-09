# test_fixtures.tf - generated to validate custom.disableVmPublicIp
#
# Both examples' underlying field values (compliant_fixture_json /
# noncompliant_fixture_json in the generator's response) were evaluated
# against the CEL condition above with a real interpreter before this file
# was written. The HCL below is a human-readable rendering of those same
# examples - double check it actually matches the validated fixture shape
# before merging; Terraform attribute names and the API's CEL field paths
# don't always spell identically (e.g. require_ssl vs requireSsl).

resource "google_compute_instance" "compliant" {
  name         = "compliant-vm"
  machine_type = "e2-micro"
  zone         = "us-central1-a"

  boot_disk {
    initialize_params {
      image = "debian-cloud/debian-11"
    }
  }

  network_interface {
    network    = "default"
    subnetwork = "default"
  }
}

resource "google_compute_instance" "noncompliant" {
  name         = "noncompliant-vm"
  machine_type = "e2-micro"
  zone         = "us-central1-a"

  boot_disk {
    initialize_params {
      image = "debian-cloud/debian-11"
    }
  }

  network_interface {
    network    = "default"
    subnetwork = "default"

    access_config {
      // Public IP allocation
    }
  }
}
