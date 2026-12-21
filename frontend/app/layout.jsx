import "./globals.css";

export const metadata = {
  title: "Twiggy Genie",
  description: "AI food-ordering agent with MCP tools and safety guardrails",
};

export default function RootLayout({ children }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
