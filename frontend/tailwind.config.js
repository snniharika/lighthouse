import forms from "@tailwindcss/forms";

/** @type {import('tailwindcss').Config} */
export default {
  darkMode: "class",
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: "#252b2a",
        muted: "#737b77",
        sage: "#8da393",
        lavender: "#b6acd0",
        bluegray: "#9eb4c3",
        sand: "#dfd3bd",
      },
      boxShadow: {
        soft: "0 10px 30px rgba(39, 49, 44, .055)",
      },
    },
  },
  plugins: [forms],
};
