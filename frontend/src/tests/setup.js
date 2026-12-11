import "@testing-library/jest-dom";
import { vi } from 'vitest';

// Mock ResizeObserver for Radix UI components
const ResizeObserverMock = vi.fn(function () {
  return {
    observe: vi.fn(),
    unobserve: vi.fn(),
    disconnect: vi.fn(),
  };
});

vi.stubGlobal('ResizeObserver', ResizeObserverMock);
vi.stubGlobal('DOMMatrix', class DOMMatrix {});

// Huntbase fork: upstream tests assert upstream branding, so run them with the
// brand layer switched off. src/tests/brand/brand.test.jsx covers it switched on.
vi.mock('../brand/brand.config', async (importOriginal) => {
  const actual = await importOriginal();
  return {
    ...actual,
    BRAND: {
      ...actual.BRAND,
      name: 'Coneshare',
      logoUrl: '/logo.svg',
      faviconUrl: null,
      termsUrl: 'https://www.coneshare.com/terms',
      privacyPolicyUrl: 'https://www.coneshare.com/privacy-policy',
      websiteUrl: '',
      showVendorLinks: true,
      viewerTheme: undefined,
      bandLogoUrl: null,
      watermarkColor: '#000000',
      welcomeText: undefined,
    },
  };
});
