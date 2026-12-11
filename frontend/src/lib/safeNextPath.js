// Only same-origin relative paths may be used as a post-login destination.
export const safeNextPath = (raw) => {
  if (typeof raw !== 'string' || !raw.startsWith('/') || raw.startsWith('//') || raw.includes('\\')) return '/'
  if (raw.startsWith('/login') || raw.startsWith('/api/')) return '/'
  return raw
}
