# Huntbase fork of Coneshare

This fork runs Huntbase's investor data room at `data.huntbase.io`. It adds Google sign-in for the console, the Huntbase brand, and production hardening on top of upstream Coneshare (MIT).

## Images

GitHub Actions builds and pushes our images to Artifact Registry. Upstream's `conesharedev/coneshare` images do not contain our changes, so don't use them.

| Trigger | Tags |
|---------|------|
| Push to `main` (after the tests in `build-ci.yml` pass) | `main`, `<short sha>` |
| GitHub release published, e.g. `v2.0.0-huntbase.1` | `2.0.0-huntbase.1`, `<short sha>` |

Images:

- `europe-west2-docker.pkg.dev/huntbase-tools/huntbase/coneshare`
- `europe-west2-docker.pkg.dev/huntbase-tools/huntbase/coneshare-mcp`

Builds are `linux/amd64` only. Sign-in to Google Cloud is keyless (GitHub OIDC to the `github-pool` provider in `huntbase-tools`, as `gh-actions-gar-publisher`). The provider and service account are the repository variables `GCP_WORKLOAD_IDENTITY_PROVIDER` and `GCP_SERVICE_ACCOUNT`.

Deploy a release tag or a SHA tag, never `main`, so a deploy can be repeated and rolled back.

## Deploying

The stack uses upstream's `coneshare/coneshare-compose` with our images:

```
CONESHARE_IMAGE=europe-west2-docker.pkg.dev/huntbase-tools/huntbase/coneshare:<tag>
CONESHARE_MCP_IMAGE=europe-west2-docker.pkg.dev/huntbase-tools/huntbase/coneshare-mcp:<tag>
```

The VM's service account needs `roles/artifactregistry.reader` on the `huntbase` repository in `huntbase-tools`. Run `docker compose exec web python manage.py migrate` after each upgrade: the image does not migrate on start. Back up the database and the data and media volumes before every upgrade.

Production settings are listed in `.env.template` (see "Production hardening" and "Google sign-in").

## Upstream

`upstream` is `coneshare/coneshare`. To take upstream changes, merge `upstream/main` into a branch and open a pull request against our `main`. Watch for conflicts in `backend/backend/settings.py`, `.env.template`, `sharelinks/views.py`, the locale files and the brand layer.

Upstream's release-please job and the daily nightly schedule are off in this fork.
