import type { Config } from "tailwindcss";

export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        surface: {
          950: "#0f1115",
          900: "#151820",
          850: "#1a1e27",
          800: "#202632",
          700: "#2d3544",
        },
        accent: {
          500: "#2fb7a5",
          600: "#259486",
        },
      },
      boxShadow: {
        panel: "0 1px 0 rgba(255,255,255,0.05) inset",
      },
    },
  },
  plugins: [],
} satisfies Config;
