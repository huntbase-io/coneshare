// Huntbase brand configuration for this fork.
//
// Everything brand-specific lives under src/brand/ (and public/brand/) so that
// merging upstream Coneshare stays cheap. Upstream files only read from here.
// Colour values are the Huntbase brand tokens v1.7 (brand.huntbase.io).

export const BRAND = {
  // Default product name and assets, used until the organisation sets its own
  // brand in Settings > Branding (those settings still win).
  name: 'Huntbase',
  logoUrl: '/brand/huntbase-mark-ink.svg',
  faviconUrl: '/brand/favicon.svg',
  websiteUrl: 'https://www.huntbase.io',
  termsUrl: 'https://www.huntbase.io/legal/terms',
  privacyPolicyUrl: 'https://www.huntbase.io/legal/privacy',
  // Upstream shows "Powered by Coneshare" credits (viewer pill, access gate,
  // sign-in), a Pro upsell for removing them, the vendor's What's new card and
  // links to coneshare.com. The MIT licence does not require any of these; the
  // LICENSE file and source headers are kept. true restores upstream.
  showVendorLinks: false,
  // Shown under the room name in the default data room hero.
  welcomeText: 'Welcome to Huntbase. Everything in this room is confidential.',
  // Client-side watermark overlay colour (server-side: WATERMARK_COLOR env).
  watermarkColor: '#7f34fa',
  // When set, the viewer and access-gate headers become one Ink band carrying
  // this lockup (styled in brand.css). Set to null for upstream headers.
  bandLogoUrl: '/brand/huntbase-lockup-white.svg',
  // Data room viewer colours used until a room sets its own (Settings >
  // Brand customisation). The room accent colours buttons and highlights.
  viewerTheme: { primary: '#14112b', secondary: '#4a4560', accent: '#7f34fa' },
};

// Ink-based neutral scale. 50, 200, 300, 500, 600 and 900 are brand tokens
// (paper-deep, rule, rule-strong, ink-subtle, ink-muted, ink); the other steps
// are interpolated between them so stock Tailwind greys never render.
const ink = {
  50: '#f4f1fa',
  100: '#edeaf5',
  200: '#e6e2f0',
  300: '#c9c2dc',
  400: '#8c86a3',
  500: '#5f5a75',
  600: '#4a4560',
  700: '#36314f',
  800: '#241f3d',
  900: '#14112b',
  950: '#0c0a1d',
};

// Violet scale. 100/200, 300, 500, 600 and 900 are brand tokens. Tailwind's
// "600 button, 700 hover" convention maps to Violet 500 / Violet 600.
const violet = {
  50: '#f7f1ff',
  100: '#efe3fe',
  200: '#efe3fe',
  300: '#dfc8fe',
  400: '#a774fc',
  500: '#7f34fa',
  600: '#7f34fa',
  700: '#6f2cdc',
  800: '#55209f',
  900: '#3d157e',
  950: '#2a0e58',
};

// Tailwind theme extension, merged in tailwind.config.js.
export const brandTailwindTheme = {
  colors: {
    gray: ink,
    slate: ink,
    zinc: ink,
    neutral: ink,
    stone: ink,
    indigo: violet,
    blue: violet,
    violet,
    purple: violet,
    black: ink[900],
    paper: '#fcfbfe',
    ink: ink[900],
  },
  fontFamily: {
    sans: ['Geist', 'system-ui', '-apple-system', '"Segoe UI"', 'sans-serif'],
    mono: ['"Geist Mono"', 'ui-monospace', 'SFMono-Regular', 'monospace'],
  },
};
