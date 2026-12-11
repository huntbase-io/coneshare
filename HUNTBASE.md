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

## Moving from Papermark

`scripts/huntbase/migrate_papermark.py` moves our Papermark data rooms into Coneshare. Papermark's API gives the structure (rooms, folders, documents, groups, per-item permissions and links) but not the files, so the files come from a local folder: rooms downloaded from Papermark's dashboard, or our source copies.

```
pip install requests
export PAPERMARK_TOKEN=...                      # read access is enough
export CONESHARE_URL=https://<host> CONESHARE_API_KEY=cs_live_...   # read_write key
python3 scripts/huntbase/migrate_papermark.py export --work ./pm-migration
python3 scripts/huntbase/migrate_papermark.py plan   --work ./pm-migration --files ./papermark-files
python3 scripts/huntbase/migrate_papermark.py import --work ./pm-migration --dry-run
python3 scripts/huntbase/migrate_papermark.py import --work ./pm-migration
python3 scripts/huntbase/migrate_papermark.py verify --work ./pm-migration
```

- `plan` matches each Papermark document to a local file by folder path and name and writes `manifest.csv`. Fill in any blank `local_path` and run it again.
- `import` creates rooms, folders, documents and the links that haven't expired, and resumes from `state.json` if re-run. Each Papermark group link becomes a Coneshare link with the group's per-item visibility and its members and domains as the allow-list.
- It also writes `redirects.csv` (import it as a Cloudflare Bulk Redirect list at cut-over) and `report.md` (external-link documents, single-document links, deny-lists and anything else that needs a person).
- `verify` checks every migrated link shows the same folders and documents as its Papermark group.
- Run it on the VM against `http://127.0.0.1:<port>` to avoid Cloudflare's 100 MB upload limit for large videos.

The work folder holds investor email addresses: keep it private and delete it after sign-off.
