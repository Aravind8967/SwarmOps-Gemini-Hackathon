terraform {
  required_version = ">= 1.5.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
  zone    = var.zone
}

# 1. Enable required GCP APIs (kept enabled on destroy to avoid breaking existing resources)
locals {
  required_apis = toset([
    "compute.googleapis.com",
    "aiplatform.googleapis.com",
    "iam.googleapis.com",
  ])

  vm_sa_roles = toset([
    "roles/aiplatform.user",
    "roles/logging.logWriter",
    "roles/monitoring.metricWriter",
  ])
}

resource "google_project_service" "enabled_apis" {
  for_each           = local.required_apis
  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

# 2. Dedicated VM Service Account with Vertex AI permissions (no JSON keys needed)
resource "google_service_account" "vm_sa" {
  project      = var.project_id
  account_id   = "swarmops-vm-sa"
  display_name = "SwarmOps GCE Runtime Service Account"

  depends_on = [google_project_service.enabled_apis]
}

resource "google_project_iam_member" "vm_sa_roles" {
  for_each = local.vm_sa_roles
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${google_service_account.vm_sa.email}"
}

# 3. Reserved Static External IP so DNS, HTTPS certs, and GitHub secrets stay stable
resource "google_compute_address" "vm_static_ip" {
  name         = "swarmops-static-ip"
  region       = var.region
  address_type = "EXTERNAL"

  depends_on = [google_project_service.enabled_apis]
}

# 4. VPC Firewall Rules (Web 80/443 + SSH 22)
resource "google_compute_firewall" "allow_web" {
  name    = "allow-swarmops-web"
  network = "default"

  allow {
    protocol = "tcp"
    ports    = ["80", "443"]
  }

  source_ranges = ["0.0.0.0/0"]
  target_tags   = ["swarmops-web"]

  depends_on = [google_project_service.enabled_apis]
}

resource "google_compute_firewall" "allow_ssh" {
  name    = "allow-swarmops-ssh"
  network = "default"

  allow {
    protocol = "tcp"
    ports    = ["22"]
  }

  source_ranges = var.ssh_source_ranges
  target_tags   = ["swarmops-ssh"]

  depends_on = [google_project_service.enabled_apis]
}

# 5. Compute Engine VM (Infrastructure only; code & DB snapshot deployed via GitHub Actions)
resource "google_compute_instance" "swarm_ops_vm" {
  name                      = var.instance_name
  machine_type              = var.machine_type
  zone                      = var.zone
  allow_stopping_for_update = true
  tags                      = ["swarmops-web", "swarmops-ssh"]

  boot_disk {
    auto_delete = true
    initialize_params {
      image = "ubuntu-os-cloud/ubuntu-2404-lts-amd64"
      size  = var.boot_disk_size_gb
      type  = "pd-balanced"
    }
  }

  network_interface {
    network = "default"
    access_config {
      nat_ip = google_compute_address.vm_static_ip.address
    }
  }

  service_account {
    email  = google_service_account.vm_sa.email
    scopes = ["https://www.googleapis.com/auth/cloud-platform"]
  }

  metadata = merge(
    {
      startup-script = file("${path.module}/startup.sh")
    },
    var.ssh_public_key != "" ? {
      ssh-keys = "${var.ssh_user}:${trimspace(var.ssh_public_key)}"
    } : {}
  )

  depends_on = [
    google_project_iam_member.vm_sa_roles,
    google_compute_firewall.allow_web,
    google_compute_firewall.allow_ssh,
  ]
}