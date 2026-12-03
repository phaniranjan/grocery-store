import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        brand: {
          50: "#f1f8f4",
          100: "#dceee2",
          600: "#1e6b43",
          700: "#175434",
          900: "#0e3320",
        },
        surface: {
          canvas: "#fafaf7",
          card: "#ffffff",
          muted: "#f2f1ec",
        },
      },
    },
  },
  plugins: [],
};

export default config;
