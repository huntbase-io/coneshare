import { createContext, useContext, useEffect, useState, useCallback } from "react";
import { authService } from "../services/authService";
import { isSafeUrl } from "../lib/utils";
import { BRAND } from "../brand/brand.config";

const BrandingContext = createContext(null);

export function BrandingProvider({ children }) {
  const [branding, setBranding] = useState({
    brandName: BRAND.name,
    brandLogoUrl: BRAND.logoUrl,
    brandWebsiteUrl: BRAND.websiteUrl || "",
    termsUrl: BRAND.termsUrl,
    privacyPolicyUrl: BRAND.privacyPolicyUrl,
  });
  const [isLoading, setIsLoading] = useState(true);

  const fetchBranding = useCallback(async () => {
    try {
      const data = await authService.getPublicSettings();
      const websiteUrl = data?.brand_website_url;
      const terms = data?.terms_url;
      const privacy = data?.privacy_policy_url;

      setBranding({
        brandName: data?.brand_name || BRAND.name,
        brandLogoUrl: data?.brand_logo_url || BRAND.logoUrl,
        brandWebsiteUrl: (websiteUrl && isSafeUrl(websiteUrl)) ? websiteUrl : (BRAND.websiteUrl || ""),
        termsUrl: (terms && isSafeUrl(terms)) ? terms : BRAND.termsUrl,
        privacyPolicyUrl: (privacy && isSafeUrl(privacy)) ? privacy : BRAND.privacyPolicyUrl,
      });
    } catch (error) {
      console.error("Failed to fetch public settings/branding:", error);
    } finally {
      setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchBranding();
  }, [fetchBranding]);

  useEffect(() => {
    const faviconElement = document.querySelector("link[rel~='icon']");
    if (faviconElement) {
      faviconElement.href = BRAND.faviconUrl || branding.brandLogoUrl || BRAND.logoUrl;
    }
  }, [branding.brandLogoUrl]);

  const value = {
    ...branding,
    isLoading,
    refetchBranding: fetchBranding,
  };

  return (
    <BrandingContext.Provider value={value}>
      {children}
    </BrandingContext.Provider>
  );
}

export function useBranding() {
  const context = useContext(BrandingContext);
  if (context === null) {
    return {
      brandName: BRAND.name,
      brandLogoUrl: BRAND.logoUrl,
      brandWebsiteUrl: BRAND.websiteUrl || "",
      termsUrl: BRAND.termsUrl,
      privacyPolicyUrl: BRAND.privacyPolicyUrl,
      isLoading: false,
      refetchBranding: async () => {},
    };
  }
  return context;
}
