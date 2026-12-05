output "vm_name" {
  description = "Compute Engine VM instance name"
  value       = google_compute_instance.swarm_ops_vm.name
}

output "vm_zone" {
  description = "Compute Engine VM zone"
  value       = google_compute_instance.swarm_ops_vm.zone
}

output "vm_external_ip" {
  description = "Reserved static public IPv4 address of the VM"
  value       = google_compute_address.vm_static_ip.address
}

output "vm_service_account_email" {
  description = "Service account attached to the VM for keyless Vertex AI authentication"
  value       = google_service_account.vm_sa.email
}

output "http_url" {
  description = "HTTP entrypoint URL (use HTTPS or localhost SSH tunnel for live browser Mic)"
  value       = "http://${google_compute_address.vm_static_ip.address}"
}

output "sslip_https_domain" {
  description = "Zero-cost wildcard domain mapping to your static IP for Caddy/Let's Encrypt HTTPS"
  value       = "${replace(google_compute_address.vm_static_ip.address, ".", "-")}.sslip.io"
}

output "ssh_command" {
  description = "SSH command to connect to the VM"
  value       = "ssh ${var.ssh_user}@${google_compute_address.vm_static_ip.address}"
}
