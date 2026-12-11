# Sign in with Google (team console)

## Strategy refs
- [Coneshare Roadmap](../strategy/coneshare-roadmap.md)
- [Authentication Flow](./auth-flow.md)

## Out of scope
- Data room viewer (investor) access and email verification: unchanged.
- SAML, generic OIDC providers, SCIM provisioning, group-to-role mapping.
- Linking several Google accounts to one console user.

## Design decisions
- Decision: Server-side authorization-code flow with PKCE (S256), `state` and `nonce`; secrets kept in the cache, keyed by a random id held only in an HttpOnly cookie.
  Rationale: No client secret or third-party JavaScript in the browser; the callback only completes in the browser that started it, and only once (the record is deleted on first use, even on failure).
  Tradeoff: Needs the shared cache (Redis) to be available during sign-in.
- Decision: Hand the SPA its normal JWT pair through a one-time, 60-second hand-off cookie (HttpOnly, SameSite=Strict, path `/api/v1/auth/google/`) exchanged by POST from `/login/sso`.
  Rationale: Reuses the existing token storage unchanged and keeps every token and code out of URLs, logs and Referer headers.
  Tradeoff: One extra round-trip after the callback.
- Decision: Validate the ID token with google-auth (signature against the provider JWKS, `aud`, `exp`) plus explicit checks for `iss`, `azp`, `nonce`, `email_verified` and the hosted-domain `hd` claim.
  Rationale: The `hd` claim is asserted by Google for Workspace accounts; an email suffix alone can belong to a consumer account.
  Tradeoff: Only Google Workspace accounts can sign in.
- Decision: Bind a console user to the first Google `sub` that signs in (`ExternalIdentity`); a different `sub` for the same email is refused.
  Rationale: A deleted and re-created mailbox cannot inherit an existing account.
  Tradeoff: Legitimate re-creation needs `python manage.py google_sso_unlink <email>`.
- Decision: `GOOGLE_SSO_DISABLE_PASSWORD_LOGIN=true` refuses every password login at `/api/v1/token/` (and public signup) before credentials are checked, for superusers too.
  Rationale: No password oracle or brute-force surface remains; the flag is ignored unless Google sign-in is fully configured, so it cannot lock everyone out by itself.
  Tradeoff: Break-glass needs host access: set the flag to false and restart the web container.

## Endpoints
| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/auth/google/start/?next=/path` | Sets the flow cookie, redirects to Google. `next` must be a relative path, otherwise `/`. |
| GET | `/api/v1/auth/google/callback/` | Google's redirect target. Exchanges the code, validates the ID token, records a `LoginActivity` with `method=google`, sets the hand-off cookie and redirects to `/login/sso`; on failure redirects to `/login?sso_error=<code>`. |
| POST | `/api/v1/auth/google/exchange/` | Consumes the hand-off cookie; returns `{access, refresh, next}`. |

All three return 404 when the feature is not configured, and share the `google_sso` throttle scope (30/min per client IP).
`GET /api/v1/public/settings/` exposes `google_sso_enabled`, `google_sso_test_provider` and `password_login_disabled`.

Error codes: `domain_not_allowed`, `email_unverified`, `user_not_found`, `user_inactive`, `identity_mismatch`, `bad_state`, `bad_nonce`, `invalid_token`, `token_exchange_failed`, `provider_error`, `rate_limited`, `account_conflict`, `server_error`, `handoff_invalid`.

## Configuration
See `.env.template` (`GOOGLE_SSO_*`). The redirect URI registered at Google must be exactly `<SITE_DOMAIN>/api/v1/auth/google/callback/`; it is built from `SITE_DOMAIN`, never from the request host.
