import { useEffect, useState } from 'react'
import { useNavigate, useLocation, useSearchParams, Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { authService } from '../services/authService'
import { APP_DISPLAY_VERSION } from '../lib/constants'
import { Button } from '../components/ui/Button'
import { useBranding } from '../contexts/BrandingProvider'
import { LanguagePicker } from '../components/common/LanguagePicker'
import { BRAND } from '../brand/brand.config';
import { safeNextPath } from '../lib/safeNextPath'

const SSO_ERROR_KEYS = {
  domain_not_allowed: 'auth.sso.errors.domainNotAllowed',
  email_unverified: 'auth.sso.errors.emailUnverified',
  user_not_found: 'auth.sso.errors.userNotFound',
  user_inactive: 'auth.sso.errors.userInactive',
  identity_mismatch: 'auth.sso.errors.identityMismatch',
  bad_state: 'auth.sso.errors.sessionExpired',
  handoff_invalid: 'auth.sso.errors.sessionExpired',
  rate_limited: 'auth.sso.errors.rateLimited',
  provider_error: 'auth.sso.errors.providerError',
}

function GoogleIcon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 48 48" className="h-5 w-5">
      <path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z"/>
      <path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z"/>
      <path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-7.9l-6.5 5C9.5 39.6 16.2 44 24 44z"/>
      <path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z"/>
    </svg>
  )
}

function LoginPage() {
  const navigate = useNavigate()
  const location = useLocation()
  const { t } = useTranslation()
  const { brandName, brandLogoUrl, brandWebsiteUrl, termsUrl, privacyPolicyUrl } = useBranding()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState(null)
  const [isLoading, setIsLoading] = useState(false)
  const [showSignupLink, setShowSignupLink] = useState(false)
  const [googleSso, setGoogleSso] = useState({ enabled: false, testProvider: false, passwordDisabled: false })
  const [searchParams] = useSearchParams()
  const ssoErrorCode = searchParams.get('sso_error')
  const ssoError = ssoErrorCode ? (SSO_ERROR_KEYS[ssoErrorCode] || 'auth.sso.errors.generic') : null

  useEffect(() => {
    let mounted = true

    const loadPublicSettings = async () => {
      try {
        const data = await authService.getPublicSettings()
        if (!mounted) return
        setShowSignupLink(Boolean(data?.enable_public_signup))
        setGoogleSso({
          enabled: Boolean(data?.google_sso_enabled),
          testProvider: Boolean(data?.google_sso_test_provider),
          passwordDisabled: Boolean(data?.google_sso_enabled && data?.password_login_disabled),
        })
      } catch (_err) {
        if (mounted) setShowSignupLink(false)
      }
    }

    loadPublicSettings()
    return () => {
      mounted = false
    }
  }, [])

  useEffect(() => {
    document.title = `${t('auth.signIn')} - ${brandName}`;
  }, [brandName, t])

  const fromLocation = location.state?.from
  const rawFrom = typeof fromLocation === 'string'
    ? fromLocation
    : fromLocation?.pathname
      ? `${fromLocation.pathname}${fromLocation.search || ''}${fromLocation.hash || ''}`
      : '/'
  const googleStartUrl = `/api/v1/auth/google/start/?${new URLSearchParams({ next: safeNextPath(rawFrom) })}`

  const handleSubmit = async (event) => {
    event.preventDefault()
    setIsLoading(true)
    setError(null)

    try {
      await authService.login(email, password)
      const from =
        rawFrom.startsWith('/') && !rawFrom.startsWith('//') && !rawFrom.startsWith('/login')
          ? rawFrom
          : '/'
      navigate(from, { replace: true })
    } catch (err) {
      setError('auth.invalidCredentials')
    } finally {
      setIsLoading(false)
    }
  }

  return (
    <div className="flex min-h-screen flex-col items-center justify-center bg-gray-50 py-12 px-4 sm:px-6 lg:px-8 dark:bg-gray-900">
      <div className="w-full max-w-md space-y-8">
        <div className="flex flex-col items-center">
          {brandLogoUrl ? (
            <div className="mb-4 flex h-16 w-16 items-center justify-center rounded-full bg-white p-2 shadow-sm border border-gray-100 dark:bg-gray-800 dark:border-gray-700">
              <img
                src={brandLogoUrl}
                alt={`${brandName} logo`}
                className="h-12 w-12 object-contain"
              />
            </div>
          ) : null}
          <h2 className="text-center text-3xl font-extrabold text-gray-900 dark:text-white">
            {t('auth.signIn')}
          </h2>
          <p className="mt-2 text-center text-sm text-gray-600 dark:text-gray-400">
            {t('auth.welcomeBack', { brandName })}
          </p>
        </div>
        {ssoError && (
          <div role="alert" className="rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-700 dark:border-red-800 dark:bg-red-950 dark:text-red-300">
            {t(ssoError)}
          </div>
        )}
        {googleSso.enabled && (
          <div className="mt-8 space-y-3">
            <a
              href={googleStartUrl}
              className="flex w-full items-center justify-center gap-3 rounded-md border border-gray-300 bg-white px-4 py-2.5 text-sm font-medium text-gray-700 shadow-sm transition-colors hover:bg-gray-50 dark:border-gray-600 dark:bg-gray-800 dark:text-gray-100 dark:hover:bg-gray-700"
            >
              <GoogleIcon />
              {t('auth.sso.google')}
            </a>
            {googleSso.testProvider && (
              <p className="text-center text-xs font-semibold text-amber-700 dark:text-amber-400">
                {t('auth.sso.testProvider')}
              </p>
            )}
            {googleSso.passwordDisabled ? (
              <p className="text-center text-xs text-gray-500 dark:text-gray-400">{t('auth.sso.passwordDisabled')}</p>
            ) : (
              <div className="flex items-center gap-3 text-xs uppercase text-gray-400">
                <span className="h-px flex-1 bg-gray-200 dark:bg-gray-700" />
                {t('auth.sso.or')}
                <span className="h-px flex-1 bg-gray-200 dark:bg-gray-700" />
              </div>
            )}
          </div>
        )}
        {!googleSso.passwordDisabled && (
        <form onSubmit={handleSubmit} className={googleSso.enabled ? 'space-y-6' : 'mt-8 space-y-6'}>
          <div className="space-y-4 rounded-md shadow-sm">
            <div>
              <label htmlFor="email" className="sr-only">
                {t('auth.email')}
              </label>
              <input
                id="email"
                type="email"
                autoComplete="email"
                required
                className="relative block w-full appearance-none rounded-md border border-gray-300 px-3 py-2 text-gray-900 placeholder-gray-500 focus:z-10 focus:border-indigo-500 focus:outline-none focus:ring-indigo-500 sm:text-sm dark:border-gray-600 dark:bg-gray-700 dark:text-white dark:placeholder-gray-400"
                placeholder="you@company.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </div>
            <div>
              <label htmlFor="password" className="sr-only">
                {t('auth.password')}
              </label>
              <input
                id="password"
                type="password"
                autoComplete="current-password"
                required
                className="relative block w-full appearance-none rounded-md border border-gray-300 px-3 py-2 text-gray-900 placeholder-gray-500 focus:z-10 focus:border-indigo-500 focus:outline-none focus:ring-indigo-500 sm:text-sm dark:border-gray-600 dark:bg-gray-700 dark:text-white dark:placeholder-gray-400"
                placeholder="••••••••"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </div>
          </div>

          {error && (
            <p className="text-sm text-red-600 dark:text-red-400">{t(error)}</p>
          )}

          <div>
            <Button
              type="submit"
              size="lg"
              disabled={isLoading}
              className="w-full active:scale-[0.98] transition-transform"
            >
              {isLoading ? t('auth.signingIn') : t('auth.signIn')}
            </Button>
          </div>
        </form>
        )}
        {showSignupLink && (
          <p className="text-center text-sm text-gray-600 dark:text-gray-400">
            {t('auth.newTo', { brandName })}{' '}
            <Link className="font-medium text-indigo-600 hover:text-indigo-500" to="/signup">
              {t('auth.signUp')}
            </Link>
          </p>
        )}

      </div>

      {/* Footer Links */}
      <div className="mt-auto pt-8 flex flex-col items-center justify-center gap-2 text-xs text-gray-400">
        <div className="flex items-center gap-3">
          <a
            href={brandWebsiteUrl || "https://www.coneshare.com/about"}
            target="_blank"
            rel="noopener noreferrer"
            className="hover:text-gray-600 transition-colors"
          >
            {t('auth.aboutBrand', { brandName: brandName || 'Coneshare' })}
          </a>
          <span className="text-gray-300">&bull;</span>
          <a
            href={termsUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="hover:text-gray-600 transition-colors"
          >
            {t('auth.terms')}
          </a>
          <span className="text-gray-300">&bull;</span>
          <a
            href={privacyPolicyUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="hover:text-gray-600 transition-colors"
          >
            {t('auth.privacy')}
          </a>
        </div>
        <div className="flex items-center gap-1.5 text-[11px] text-gray-400/80">
          {BRAND.showVendorLinks && <span>
            {t('viewer.poweredBy')}{' '}<a href="https://www.coneshare.com/" target="_blank" rel="noopener noreferrer" className="text-gray-900 hover:text-gray-700 dark:text-gray-100 dark:hover:text-gray-300 font-semibold underline transition-colors">Coneshare</a>
          </span>}
          {APP_DISPLAY_VERSION && (
            <>
              {BRAND.showVendorLinks && <span className="text-gray-300 select-none">&bull;</span>}
              <span>{`ver-${APP_DISPLAY_VERSION}`}</span>
            </>
          )}
          <span className="text-gray-300 select-none">&bull;</span>
          <LanguagePicker />
        </div>
      </div>
    </div>
  )
}

export default LoginPage
