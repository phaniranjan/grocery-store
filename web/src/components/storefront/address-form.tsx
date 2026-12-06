"use client";

import { useEffect, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import type { CreateCustomerAddressRequest } from "@/lib/customers/types";

export interface AddressFormProps {
  idPrefix?: string;
  submitLabel?: string;
  isSubmitting?: boolean;
  defaultIsDefault?: boolean;
  onSubmitAddress: (payload: CreateCustomerAddressRequest) => Promise<{ ok: boolean; error?: string }>;
  onCancel?: () => void;
}

const IRISH_EIRCODE_REGEX = /^(?:[AC-FHKNPRTV-Y][0-9]{2}|D6W)\s?[0-9AC-FHKNPRTV-Y]{4}$/i;

export function AddressForm({
  idPrefix = "addr",
  submitLabel = "Add Address",
  isSubmitting = false,
  defaultIsDefault = false,
  onSubmitAddress,
  onCancel,
}: AddressFormProps) {
  const [label, setLabel] = useState("Home");
  const [line1, setLine1] = useState("");
  const [line2, setLine2] = useState("");
  const [city, setCity] = useState("");
  const [county, setCounty] = useState("");
  const [eircode, setEircode] = useState("");
  const [deliveryNotes, setDeliveryNotes] = useState("");
  const [isDefault, setIsDefault] = useState(defaultIsDefault);
  const [formError, setFormError] = useState<string | null>(null);

  useEffect(() => {
    setIsDefault(defaultIsDefault);
  }, [defaultIsDefault]);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFormError(null);

    const payload: CreateCustomerAddressRequest = {
      label: label.trim(),
      line_1: line1.trim(),
      line_2: line2.trim() || null,
      city: city.trim(),
      county: county.trim(),
      eircode: eircode.trim().toUpperCase(),
      delivery_notes: deliveryNotes.trim() || null,
      is_default: isDefault,
    };

    if (!payload.label || !payload.line_1 || !payload.city || !payload.county || !payload.eircode) {
      setFormError("Label, address line 1, city, county, and Eircode are required.");
      return;
    }
    if (!IRISH_EIRCODE_REGEX.test(payload.eircode)) {
      setFormError("Invalid Irish Eircode format (expected e.g. 'D02 X285').");
      return;
    }

    const result = await onSubmitAddress(payload);
    if (!result.ok) {
      setFormError(result.error ?? "Unable to save address.");
      return;
    }

    setLine1("");
    setLine2("");
    setCity("");
    setCounty("");
    setEircode("");
    setDeliveryNotes("");
    setIsDefault(false);
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-3.5">
      <div className="grid gap-3 sm:grid-cols-2">
        <div>
          <label
            htmlFor={`${idPrefix}-label`}
            className="block text-xs font-semibold text-stone-700"
          >
            Address label
          </label>
          <input
            id={`${idPrefix}-label`}
            type="text"
            required
            maxLength={64}
            value={label}
            onChange={(event) => setLabel(event.target.value)}
            placeholder="Home or Office"
            className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
          />
        </div>

        <div>
          <label
            htmlFor={`${idPrefix}-eircode`}
            className="block text-xs font-semibold text-stone-700"
          >
            Eircode
          </label>
          <input
            id={`${idPrefix}-eircode`}
            type="text"
            required
            maxLength={10}
            autoComplete="postal-code"
            value={eircode}
            onChange={(event) => setEircode(event.target.value)}
            placeholder="D02 X285"
            className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm uppercase text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
          />
        </div>
      </div>

      <div>
        <label
          htmlFor={`${idPrefix}-line1`}
          className="block text-xs font-semibold text-stone-700"
        >
          Address line 1
        </label>
        <input
          id={`${idPrefix}-line1`}
          type="text"
          required
          maxLength={200}
          autoComplete="address-line1"
          value={line1}
          onChange={(event) => setLine1(event.target.value)}
          placeholder="14 Grafton Street"
          className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
        />
      </div>

      <div>
        <label
          htmlFor={`${idPrefix}-line2`}
          className="block text-xs font-semibold text-stone-700"
        >
          Address line 2 (optional)
        </label>
        <input
          id={`${idPrefix}-line2`}
          type="text"
          maxLength={200}
          autoComplete="address-line2"
          value={line2}
          onChange={(event) => setLine2(event.target.value)}
          placeholder="Apartment, floor, or suite"
          className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
        />
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        <div>
          <label
            htmlFor={`${idPrefix}-city`}
            className="block text-xs font-semibold text-stone-700"
          >
            City
          </label>
          <input
            id={`${idPrefix}-city`}
            type="text"
            required
            maxLength={100}
            autoComplete="address-level2"
            value={city}
            onChange={(event) => setCity(event.target.value)}
            placeholder="Dublin"
            className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
          />
        </div>

        <div>
          <label
            htmlFor={`${idPrefix}-county`}
            className="block text-xs font-semibold text-stone-700"
          >
            County
          </label>
          <input
            id={`${idPrefix}-county`}
            type="text"
            required
            maxLength={64}
            autoComplete="address-level1"
            value={county}
            onChange={(event) => setCounty(event.target.value)}
            placeholder="Dublin"
            className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
          />
        </div>
      </div>

      <div>
        <label
          htmlFor={`${idPrefix}-notes`}
          className="block text-xs font-semibold text-stone-700"
        >
          Delivery instructions (optional)
        </label>
        <input
          id={`${idPrefix}-notes`}
          type="text"
          maxLength={500}
          value={deliveryNotes}
          onChange={(event) => setDeliveryNotes(event.target.value)}
          placeholder="Gate code, safe place, or doorbell note"
          className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
        />
      </div>

      <label className="flex items-center gap-2 text-xs text-stone-700">
        <input
          type="checkbox"
          checked={isDefault}
          onChange={(event) => setIsDefault(event.target.checked)}
          className="h-4 w-4 rounded border-stone-300 text-brand-600"
        />
        <span>Set as default delivery address</span>
      </label>

      {formError ? (
        <p
          role="alert"
          className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-800"
        >
          {formError}
        </p>
      ) : null}

      <div className="flex flex-wrap gap-2">
        <Button type="submit" variant="primary" disabled={isSubmitting} className="min-h-10 text-xs">
          {isSubmitting ? "Saving..." : submitLabel}
        </Button>
        {onCancel ? (
          <Button
            type="button"
            variant="ghost"
            disabled={isSubmitting}
            onClick={onCancel}
            className="min-h-10 text-xs"
          >
            Cancel
          </Button>
        ) : null}
      </div>
    </form>
  );
}
