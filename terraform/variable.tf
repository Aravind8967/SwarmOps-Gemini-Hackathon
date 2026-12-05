variable "project_id" {
  description = "GCP Project ID hosting SwarmOps infrastructure and Vertex AI"
  type        = string
  default     = "project-f05a094b-17fb-4b57-b4e"
}

variable "region" {
  description = "GCP Region (pinned near India for low-latency Vertex AI Live Voice)"
  type        = string
  default     = "asia-south1"
}

variable "zone" {
  description = "GCP Compute Engine Zone"
  type        = string
  default     = "asia-south1-a"
}

variable "instance_name" {
  description = "Compute Engine VM instance name (RFC1035 lowercase/hyphens only)"
  type        = string
  default     = "swarm-ops-vm"
}

variable "machine_type" {
  description = "GCE machine type for PostgreSQL + pgvector, FastAPI, and Nginx"
  type        = string
  default     = "e2-standard-2"
}

variable "boot_disk_size_gb" {
  description = "VM boot disk size in GB"
  type        = number
  default     = 30
}

variable "ssh_user" {
  description = "Linux username on the GCE VM for SSH and GitHub Actions deployment"
  type        = string
  default     = "ubuntu"
}

variable "ssh_public_key" {
  description = "Optional SSH public key content for ssh_user (recommended for GitHub Actions SCP/SSH deploy)"
  type        = string
  default     = ""
}

variable "ssh_source_ranges" {
  description = "CIDR ranges permitted for SSH (port 22). Restrict to your IP / IAP / runner IPs in production."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}
