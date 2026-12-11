import { render, waitFor } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { MemoryRouter } from "react-router-dom";
import SsoCompletePage from "../../pages/SsoCompletePage";
import { authService } from "../../services/authService";
import "../../i18n";

vi.mock("../../services/authService");

const mockedNavigate = vi.fn();
vi.mock("react-router-dom", async () => {
  const actual = await vi.importActual("react-router-dom");
  return { ...actual, useNavigate: () => mockedNavigate };
});

describe("SsoCompletePage", () => {
  const replace = vi.fn();
  const originalLocation = window.location;

  beforeEach(() => {
    vi.resetAllMocks();
    Object.defineProperty(window, "location", { configurable: true, value: { ...originalLocation, replace } });
  });
  afterEach(() => {
    Object.defineProperty(window, "location", { configurable: true, value: originalLocation });
  });

  it("exchanges the hand-off once and continues to a safe path", async () => {
    authService.completeGoogleSignIn.mockResolvedValue({ next: "//evil.example" });
    render(<MemoryRouter><SsoCompletePage /></MemoryRouter>);
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/"));
    expect(authService.completeGoogleSignIn).toHaveBeenCalledTimes(1);
  });

  it("returns to the login page with an error when the hand-off is invalid", async () => {
    authService.completeGoogleSignIn.mockRejectedValue(new Error("400"));
    render(<MemoryRouter><SsoCompletePage /></MemoryRouter>);
    await waitFor(() =>
      expect(mockedNavigate).toHaveBeenCalledWith("/login?sso_error=handoff_invalid", { replace: true })
    );
  });
});
