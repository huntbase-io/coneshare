import { useEffect, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { authService } from '../services/authService'
import { safeNextPath } from '../lib/safeNextPath'

// Landing page after the Google callback: trades the one-time HttpOnly
// hand-off cookie for the normal session tokens, then continues.
function SsoCompletePage() {
  const navigate = useNavigate()
  const { t } = useTranslation()
  const started = useRef(false)

  useEffect(() => {
    if (started.current) return
    started.current = true
    authService
      .completeGoogleSignIn()
      .then((data) => {
        // Full reload so user/session providers initialise with the new tokens.
        window.location.replace(safeNextPath(data?.next))
      })
      .catch(() => {
        navigate('/login?sso_error=handoff_invalid', { replace: true })
      })
  }, [navigate])

  return (
    <div className="flex min-h-screen items-center justify-center bg-gray-50 text-sm text-gray-600 dark:bg-gray-900 dark:text-gray-300">
      {t('auth.sso.completing')}
    </div>
  )
}

export default SsoCompletePage
