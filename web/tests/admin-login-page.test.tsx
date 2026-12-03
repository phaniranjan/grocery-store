import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import AdminLoginPage from "@/app/(admin)/admin/login/page";

describe("AdminLoginPage", () => {
  it("renders accessible admin sign-in form fields and pending API integration notice", () => {
    render(<AdminLoginPage />);

    expect(
      screen.getByRole("heading", { name: /store operations sign in/i }),
    ).toBeInTheDocument();

    const emailInput = screen.getByLabelText(/work email/i);
    const passwordInput = screen.getByLabelText(/password/i);

    expect(emailInput).toHaveAttribute("type", "email");
    expect(emailInput).toHaveAttribute("autocomplete", "email");
    expect(passwordInput).toHaveAttribute("type", "password");
    expect(passwordInput).toHaveAttribute("autocomplete", "current-password");

    expect(
      screen.getByText(/typed openapi authentication client/i),
    ).toBeInTheDocument();
  });

  it("validates empty form submission client-side without duplicating backend auth logic", async () => {
    const user = userEvent.setup();
    render(<AdminLoginPage />);

    await user.click(screen.getByRole("button", { name: /sign in to admin portal/i }));

    expect(
      screen.getByRole("alert"),
    ).toHaveTextContent(/enter both your work email and password/i);
  });

  it("reports placeholder status when valid credentials shape is submitted before Cycle 1.5.2", async () => {
    const user = userEvent.setup();
    render(<AdminLoginPage />);

    await user.type(screen.getByLabelText(/work email/i), "manager@grocerystore.ie");
    await user.type(screen.getByLabelText(/password/i), "ExamplePassword123!");
    await user.click(screen.getByRole("button", { name: /sign in to admin portal/i }));

    expect(screen.getByRole("status")).toHaveTextContent(
      /backend auth integration is scheduled for cycle 1\.5\.2/i,
    );
  });
});
