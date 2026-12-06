import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { SiteFooter } from "@/components/layout/site-footer";
import { SiteHeader } from "@/components/layout/site-header";
import { Button } from "@/components/ui/button";

describe("shared layout and UI primitives", () => {
  it("renders storefront header navigation and portal switch link", () => {
    render(<SiteHeader variant="storefront" />);

    expect(screen.getByRole("link", { name: /grocery store/i })).toHaveAttribute("href", "/");
    expect(screen.getByRole("link", { name: /browse catalogue/i })).toHaveAttribute(
      "href",
      "/catalogue",
    );
    expect(screen.getByRole("link", { name: /cart/i })).toHaveAttribute("href", "/cart");
    expect(screen.getByRole("link", { name: /sign in/i })).toHaveAttribute("href", "/account");
    expect(screen.getByRole("link", { name: /staff portal/i })).toHaveAttribute(
      "href",
      "/admin/login",
    );
  });

  it("renders admin header navigation back to storefront", () => {
    render(<SiteHeader variant="admin" />);

    expect(screen.getByText(/operations portal/i)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /^inventory$/i })).toHaveAttribute(
      "href",
      "/admin/inventory",
    );
    expect(screen.getByRole("link", { name: /view storefront/i })).toHaveAttribute("href", "/");
  });

  it("renders footer with Irish EUR and fulfilment context", () => {
    render(<SiteFooter />);

    expect(screen.getByText(/home delivery & store collection/i)).toBeInTheDocument();
    expect(screen.getByText(/eur/i)).toBeInTheDocument();
  });

  it("renders accessible button variants", () => {
    render(
      <Button type="button" variant="secondary">
        Continue
      </Button>,
    );

    const button = screen.getByRole("button", { name: /continue/i });
    expect(button).toHaveAttribute("type", "button");
  });

  it("uses widened max-w-7xl containers in storefront header and footer", () => {
    const { container } = render(
      <>
        <SiteHeader variant="storefront" />
        <SiteFooter />
      </>,
    );

    const headerInner = container.querySelector("header > div");
    const footerInner = container.querySelector("footer > div");
    expect(headerInner).toHaveClass("max-w-7xl");
    expect(footerInner).toHaveClass("max-w-7xl");
  });
});
