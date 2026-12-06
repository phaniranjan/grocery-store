import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { SiteFooter } from "@/components/layout/site-footer";
import { SiteHeader } from "@/components/layout/site-header";
import { Button } from "@/components/ui/button";

describe("shared layout and UI primitives", () => {
  it("renders storefront header navigation, catalogue search form, and portal switch link", () => {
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

    const searchForm = screen.getByRole("search", { name: /catalogue search/i });
    expect(searchForm).toHaveAttribute("action", "/catalogue");
    expect(searchForm).toHaveAttribute("method", "get");
    const searchInput = within(searchForm).getByRole("searchbox", { name: /search catalogue/i });
    expect(searchInput).toHaveAttribute("name", "q");
    expect(within(searchForm).getByRole("button", { name: /search catalogue/i })).toHaveAttribute(
      "type",
      "submit",
    );
  });

  it("renders admin header navigation back to storefront without storefront search", () => {
    render(<SiteHeader variant="admin" />);

    expect(screen.getByText(/operations portal/i)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /^inventory$/i })).toHaveAttribute(
      "href",
      "/admin/inventory",
    );
    expect(screen.getByRole("link", { name: /view storefront/i })).toHaveAttribute("href", "/");
    expect(screen.queryByRole("search")).not.toBeInTheDocument();
  });

  it("renders structured storefront footer with real routes and no internal scaffolding", () => {
    render(<SiteFooter />);

    expect(screen.getByText(/home delivery & store collection/i)).toBeInTheDocument();
    expect(screen.getByText(/grocery store — ireland \(eur\)/i)).toBeInTheDocument();
    expect(screen.queryByText(/cycle 1\.5\.1/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/api target:/i)).not.toBeInTheDocument();

    expect(screen.getByRole("link", { name: /browse catalogue/i })).toHaveAttribute(
      "href",
      "/catalogue",
    );
    expect(screen.getByRole("link", { name: /shopping cart/i })).toHaveAttribute("href", "/cart");
    expect(screen.getByRole("link", { name: /customer account/i })).toHaveAttribute(
      "href",
      "/account",
    );
    expect(screen.getByRole("link", { name: /my orders/i })).toHaveAttribute("href", "/orders");
    expect(screen.getByRole("link", { name: /staff portal/i })).toHaveAttribute(
      "href",
      "/admin/login",
    );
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
