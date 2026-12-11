Huntbase brand overrides for Django templates (emails).

Set `EXTRA_TEMPLATE_DIRS=brand/templates` in the app environment. Django then
looks here before the app template directories, so any file with the same path
as an upstream template (for example `sharelinks/verification_email.html`)
replaces it without editing the upstream file. Unset the variable, or delete a
file here, to fall back to upstream. The overrides are English only.
