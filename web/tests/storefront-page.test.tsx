import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import StorefrontHomePage from "@/app/(storefront)/page";

describe("StorefrontHomePage", () => {
  it("renders the Grocery Store landing shell with delivery and collection info", () => {
    render(<StorefrontHomePage />);

    expect(
      screen.getByRole("heading", { name: /fresh groceries, delivered to your door\./i }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        /browse everyday essentials and choose home delivery or store collection\./i,
      ),
    ).toBeInTheDocument();

    expect(screen.getByText(/fresh vegetables/i)).toBeInTheDocument();
    expect(screen.getByText(/dairy & essentials/i)).toBeInTheDocument();
    expect(screen.queryByText(/shell only/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/week 3/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/awaiting live backend catalogue sync/i)).not.toBeInTheDocument();
  });

  it("does not embed hardcoded product prices or mock catalogue totals", () => {
    render(<StorefrontHomePage />);

    expect(screen.queryByText(/€\s*\d+\.\d{2}/)).not.toBeInTheDocument();
  });
});
