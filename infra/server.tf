# overfast-api-prod. The server predates this config and is imported, never recreated: Postgres keeps history
# Blizzard cannot hand back (player_snapshots, hero_stats_snapshots) on the root disk, so a replace loses it.
# Software on the host is set up by scripts/vps/README.md and deployed by .github/workflows/release.yaml.
import {
  to = hcloud_server.prod
  id = "116828623"
}

resource "hcloud_ssh_key" "admin" {
  name       = "admin"
  public_key = file("${path.module}/keys/admin.pub")
}

resource "hcloud_ssh_key" "deploy" {
  name       = "github-deploy"
  public_key = file("${path.module}/keys/deploy.pub")
}

# Mirrors ufw on the host, which stays as the second layer. SSH open to the world: the GitHub-hosted deploy
# runners have no fixed addresses; keys only (/etc/ssh/sshd_config.d/50-overfast-hardening.conf).
resource "hcloud_firewall" "prod" {
  name = "overfast-api-prod"
  dynamic "rule" {
    for_each = ["22", "80", "443"]
    content {
      direction  = "in"
      protocol   = "tcp"
      port       = rule.value
      source_ips = ["0.0.0.0/0", "::/0"]
    }
  }
  rule {
    direction  = "in"
    protocol   = "udp"
    port       = "443"
    source_ips = ["0.0.0.0/0", "::/0"]
  }
  rule {
    direction  = "in"
    protocol   = "icmp"
    source_ips = ["0.0.0.0/0", "::/0"]
  }
}

resource "hcloud_server" "prod" {
  name         = "overfast-api-prod"
  server_type  = "cx32"
  image        = "ubuntu-24.04"
  location     = "fsn1"
  ssh_keys     = [hcloud_ssh_key.admin.id, hcloud_ssh_key.deploy.id]
  firewall_ids = [hcloud_firewall.prod.id]
  labels       = { app = "overfast-api" }

  # Any of these forces a replace on an imported server; they only matter for a rebuild.
  lifecycle {
    prevent_destroy = true
    ignore_changes  = [image, ssh_keys, user_data]
  }
}

output "prod_ipv4" {
  value = hcloud_server.prod.ipv4_address
}

output "prod_ipv6" {
  value = hcloud_server.prod.ipv6_address
}
