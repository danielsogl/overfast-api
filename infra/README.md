# Infrastructure

OpenTofu configuration of the Hetzner Cloud server `overfast-api-prod` (fsn1): the server itself, its cloud
firewall and the SSH keys registered in the project. Changes go through pull requests only:
`.github/workflows/infra.yml` shows the plan on the PR and applies it on `main`. The app is deployed by
`release.yaml`, the host software is set up by `scripts/vps/README.md`. DNS (`api.mercy-stats.app`) lives at
Cloudflare and is not managed here.

## Cloudflare (zone `mercy-stats.app`, set by hand)

The API record is proxied and the firewall lets only Cloudflare reach 80 and 443. Switching the record to "DNS only"
therefore takes the API down unless the firewall is opened first.

Two cache rules on `api.mercy-stats.app`; responses with status 400 and above are never cached:

| Paths | Edge TTL |
|---|---|
| `/heroes`, `/heroes/{key}`, `/roles`, `/maps`, `/gamemodes` | 2 h, overriding the origin's 24 h |
| `/heroes/stats`, `/heroes/stats/history`, `/patch-notes` | from the origin's `Cache-Control` |

After a deploy that changes this data, purge the zone cache or wait for the TTL. `/players` and `/push` stay uncached.

The server predates this config and was taken over with an `import` block. It is never recreated:
`prevent_destroy` guards it, and `image`, `ssh_keys` and `user_data` are ignored because each of them forces a
replace. Postgres history is on the root disk; see "Postgres is not only cache" in `CLAUDE.md`.

## Local checks

```sh
cd infra
tofu fmt -recursive
tofu init -backend=false && tofu validate
```

A local `tofu plan` needs the same environment as the workflow (below); the PR plan is normally enough.

## One-time setup by the owner

1. Hetzner, in the project Mercy (it holds `overfast-api-prod`): an API token with Read & Write; Object Storage bucket
   `overfast-tofu-state` in fsn1 (private) and S3 credentials for it.
2. GitHub environment `infra` with the secrets `HCLOUD_TOKEN`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` and
   `TOFU_STATE_PASSPHRASE` (at least 16 characters; losing it makes the state unreadable). Then the repository
   variable `INFRA_ENABLED=true`.

## Keys in `keys/`

Public halves only, taken from the host on 2026-12-12: `admin.pub` (owner, `~/.ssh/id_hetzner_vserver`, managed
by nix-darwin), `deploy.pub` (the release workflow, private half in the `VPS_SSH_KEY` secret) and
`host_ed25519.pub` (the server's SSH host key, to check against instead of trusting on first use). Registering a
key here does not put it on the running server: `ssh_keys` only applies to a rebuild or the rescue system.
Rotating one means changing `/root/.ssh/authorized_keys` on the host and swapping the public half here.
