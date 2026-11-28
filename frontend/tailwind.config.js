/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: {
          950: "#08090f",
          900: "#0c0e16",
          850: "#10131d",
          800: "#151925",
          700: "#1d2231",
          600: "#2a3042",
          500: "#3b4358",
        },
        mist: {
          100: "#eef1f8",
          200: "#d6dbe8",
          300: "#a9b2c7",
          400: "#7c879f",
          500: "#5c667c",
        },
        owl: {
          300: "#ffd27a",
          400: "#f6b545",
          500: "#e39b23",
        },
        sage: { 400: "#5fd6a4", 500: "#35b988" },
        sky: { 400: "#6fa8ff", 500: "#4a86e8" },
        rose: { 400: "#ff7d8a", 500: "#e8556a" },
        violet: { 400: "#b399ff", 500: "#8f6bff" },
      },
      fontFamily: {
        sans: ["Inter", "system-ui", "-apple-system", "Segoe UI", "sans-serif"],
        mono: ["JetBrains Mono", "ui-monospace", "SFMono-Regular", "monospace"],
      },
      boxShadow: {
        panel: "0 1px 0 rgba(255,255,255,0.04) inset, 0 18px 40px -24px rgba(0,0,0,0.9)",
      },
    },
  },
  plugins: [],
};
