variable "state_passphrase" {
  description = "Passphrase of the state encryption (at least 16 characters)."
  type        = string
  sensitive   = true
}
