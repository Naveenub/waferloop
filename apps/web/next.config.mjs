// Static export: apps/api serves apps/web/out (see apps/api/main.py). No server runtime, no image optimizer, no remote fonts.
/** @type {import('next').NextConfig} */
export default {
  output: "export",
  images: { unoptimized: true },
  reactStrictMode: true,
  poweredByHeader: false,
};
