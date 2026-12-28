# overfast-api-prod in the Hetzner project Mercy. Everything here predates this config and is imported, never
# recreated: Postgres keeps history Blizzard cannot hand back (player_snapshots, hero_stats_snapshots) on the root
# disk, so a replace loses it. Software on the host is set up by scripts/vps/README.md and deployed by
# .github/workflows/release.yaml.
import {
  to = hcloud_server.prod
  id = "116828623"
}

import {
  to = hcloud_firewall.prod
  id = "10368788"
}

import {
  to = hcloud_primary_ip.ipv4
  id = "112658565"
}

import {
  to = hcloud_primary_ip.ipv6
  id = "112658566"
}

# Was "me@danielsogl.de" with a key that is on neither the host nor this Mac; replaced by admin.pub.
import {
  to = hcloud_ssh_key.admin
  id = "109248427"
}

resource "hcloud_ssh_key" "admin" {
  name       = "admin"
  public_key = file("${path.module}/keys/admin.pub")
}

resource "hcloud_ssh_key" "deploy" {
  name       = "github-deploy"
  public_key = file("${path.module}/keys/deploy.pub")
}

# cloudflare.com/ips-v4 and ips-v6 as of 2026-12-28. trusted_proxies in scripts/vps/Caddyfile holds the same list:
# change both together. A range missing here makes the API unreachable through that part of Cloudflare.
locals {
  cloudflare_ips = [
    "173.245.48.0/20",
    "103.21.244.0/22",
    "103.22.200.0/22",
    "103.31.4.0/22",
    "141.101.64.0/18",
    "108.162.192.0/18",
    "190.93.240.0/20",
    "188.114.96.0/20",
    "197.234.240.0/22",
    "198.41.128.0/17",
    "162.158.0.0/15",
    "104.16.0.0/13",
    "104.24.0.0/14",
    "172.64.0.0/13",
    "131.0.72.0/22",
    "2400:cb00::/32",
    "2606:4700::/32",
    "2803:f800::/32",
    "2405:b500::/32",
    "2405:8100::/32",
    "2a06:98c0::/29",
    "2c0f:f248::/32",
  ]
}

# 80 and 443 only from Cloudflare, so its WAF and DDoS protection cannot be bypassed. Certificate renewal (HTTP-01)
# also arrives through the proxy, on port 80.
#
# ufw on the host stays as the second layer. SSH open to the world: the GitHub-hosted deploy runners have no fixed
# addresses; keys only (/etc/ssh/sshd_config.d/50-overfast-hardening.conf). ufw also opens 443/udp for HTTP/3,
# which this firewall has never let through.
resource "hcloud_firewall" "prod" {
  name = "firewall-1"
  rule {
    direction  = "in"
    protocol   = "tcp"
    port       = "22"
    source_ips = ["0.0.0.0/0", "::/0"]
  }
  dynamic "rule" {
    for_each = ["80", "443"]
    content {
      direction  = "in"
      protocol   = "tcp"
      port       = rule.value
      source_ips = local.cloudflare_ips
    }
  }
  rule {
    direction  = "in"
    protocol   = "icmp"
    source_ips = ["0.0.0.0/0", "::/0"]
  }
}

# api.mercy-stats.app points at the IPv4. Hetzner created both with auto_delete, so deleting the server would have
# released the address the DNS record names.
resource "hcloud_primary_ip" "ipv4" {
  name              = "primary_ip-112658565"
  type              = "ipv4"
  assignee_type     = "server"
  assignee_id       = hcloud_server.prod.id
  auto_delete       = false
  delete_protection = true
}

resource "hcloud_primary_ip" "ipv6" {
  name              = "primary_ip-112658566"
  type              = "ipv6"
  assignee_type     = "server"
  assignee_id       = hcloud_server.prod.id
  auto_delete       = false
  delete_protection = true
}

resource "hcloud_server" "prod" {
  name               = "overfast-api-prod"
  server_type        = "cx33"
  image              = "docker-ce"
  location           = "fsn1"
  ssh_keys           = [hcloud_ssh_key.admin.id, hcloud_ssh_key.deploy.id]
  firewall_ids       = [hcloud_firewall.prod.id]
  delete_protection  = true
  rebuild_protection = true

  # Any of these forces a replace on an imported server; they only matter for a rebuild.
  lifecycle {
    prevent_destroy = true
    ignore_changes  = [image, ssh_keys, user_data, public_net]
  }
}

output "prod_ipv4" {
  value = hcloud_primary_ip.ipv4.ip_address
}

output "prod_ipv6" {
  value = hcloud_primary_ip.ipv6.ip_address
}
