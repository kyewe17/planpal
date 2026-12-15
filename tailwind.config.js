/** @type {import('tailwindcss').Config} */
module.exports = {
  // Python files are scanned too because they contain class names built at
  // runtime (heat levels, availability states).
  content: [
    "./templates/**/*.html",
    "./static/js/**/*.js",
    "./availability.py",
  ],
  safelist: [
    { pattern: /^heat-[0-4]$/ },
    { pattern: /^state-(none|yes|maybe)$/ },
    { pattern: /^toast-(success|error|info)$/ },
    { pattern: /^badge-(open|closed|brand|maybe)$/ },
  ],
  theme: {
    extend: {
      colors: {
        ink: {
          700: "#1d2a44",
          800: "#131d33",
          850: "#0f172a",
          900: "#0b1223",
          950: "#070b16",
        },
        brand: {
          50: "#eef2ff",
          100: "#e0e7ff",
          200: "#c7d2fe",
          300: "#a5b4fc",
          400: "#818cf8",
          500: "#6366f1",
          600: "#4f46e5",
          700: "#4338ca",
        },
      },
      fontFamily: {
        sans: [
          "Inter",
          "ui-sans-serif",
          "system-ui",
          "-apple-system",
          "Segoe UI",
          "Roboto",
          "Helvetica Neue",
          "Arial",
          "sans-serif",
        ],
      },
      boxShadow: {
        card: "0 1px 0 rgba(255,255,255,0.04), 0 24px 48px -32px rgba(0,0,0,0.9)",
      },
      keyframes: {
        "fade-in": {
          from: { opacity: "0", transform: "translateY(-4px)" },
          to: { opacity: "1", transform: "none" },
        },
        "pop-in": {
          from: { opacity: "0", transform: "scale(0.96)" },
          to: { opacity: "1", transform: "none" },
        },
      },
      animation: {
        "fade-in": "fade-in 180ms ease-out",
        "pop-in": "pop-in 140ms ease-out",
      },
    },
  },
  plugins: [],
};
