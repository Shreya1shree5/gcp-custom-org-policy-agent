output "service_url" {
  value       = google_cloud_run_v2_service.generator_agent.uri
  description = "Set this as the GENERATE_AGENT_URL repo variable in GitHub"
}
