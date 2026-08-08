variable "org_id" {
  type        = string
  description = "GCP organization ID that generated custom constraints/policies under generated-policies/ are scoped to. Every generated resource references this instead of a literal org ID."
}
