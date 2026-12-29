import type { Metadata, Viewport } from "next";
import "./globals.css";

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  maximumScale: 5,
  themeColor: "#060d17",
};

export const metadata: Metadata = {
  title: {
    default: "Sri Lanka SOS — Live Multi-Hazard Disaster, Weather & Emergency Alerts",
    template: "%s | Sri Lanka SOS",
  },
  description:
    "Sri Lanka SOS provides real-time nationwide multi-hazard alerts across all 14,043 Grama Niladhari (GN) and 339 Divisional Secretariat (DS) divisions: landslides, river floods, urban flash floods, reservoir spillways, lightning, cyclones, fires, power blackouts, earthquakes, tsunami, air quality, coastal waves, dengue & space weather.",
  keywords: [
    "Sri Lanka SOS",
    "Sri Lanka flood alert",
    "Sri Lanka landslide warning",
    "Sri Lanka weather live",
    "Sri Lanka disaster alert",
    "Sri Lanka river water level",
    "Sri Lanka lightning thunderstorm",
    "Sri Lanka reservoir spillway",
    "Sri Lanka flash flood GN division",
    "Sri Lanka cyclone tsunami earthquake",
    "Sri Lanka dengue risk DS division",
    "Sri Lanka air quality AQI",
  ],
  authors: [{ name: "Sri Lanka SOS" }],
  creator: "Sri Lanka SOS",
  publisher: "Sri Lanka SOS",
  robots: {
    index: true,
    follow: true,
    googleBot: {
      index: true,
      follow: true,
      "max-snippet": -1,
      "max-image-preview": "large",
    },
  },
  openGraph: {
    type: "website",
    locale: "en_LK",
    siteName: "Sri Lanka SOS",
    title: "Sri Lanka SOS — Live Multi-Hazard Disaster & Emergency Alerts",
    description:
      "Real-time Sri Lanka disaster intelligence across 14,043 GN & 339 DS divisions: floods, landslides, spillways, flash floods, lightning, cyclones, fires, earthquakes, tsunami & air quality.",
  },
  twitter: {
    card: "summary_large_image",
    title: "Sri Lanka SOS — Live Multi-Hazard Alerts",
    description:
      "Live Sri Lanka multi-hazard risk dashboard covering all 14,043 GN divisions and 339 DS divisions in Sri Lanka Standard Time (SLST).",
  },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  const jsonLd = {
    "@context": "https://schema.org",
    "@type": "WebApplication",
    name: "Sri Lanka SOS",
    applicationCategory: "Emergency & Weather Intelligence",
    operatingSystem: "Any",
    areaServed: {
      "@type": "Country",
      name: "Sri Lanka",
    },
    description:
      "Real-time Sri Lanka multi-hazard monitoring covering landslides, river floods, urban flash floods, reservoir spillways, lightning, cyclones, fires, power blackouts, earthquakes, tsunami, air quality, coastal waves, dengue climate suitability, and space weather.",
  };

  return (
    <html lang="en" className="dark">
      <head>
        <script
          type="application/ld+json"
          dangerouslySetInnerHTML={{ __html: JSON.stringify(jsonLd) }}
        />
      </head>
      <body className="min-h-screen antialiased bg-[#060d17] text-slate-100 overflow-x-hidden">
        {children}
      </body>
    </html>
  );
}
