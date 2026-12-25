/** @type {import('next').NextConfig} */
function resolveClerkFapiOrigin(publishableKey) {
  if (!publishableKey || typeof publishableKey !== 'string') return null;
  const parts = publishableKey.trim().split('_');
  if (parts.length < 3) return null;
  try {
    const decoded = Buffer.from(parts.slice(2).join('_'), 'base64')
      .toString('utf8')
      .replace(/\$+$/, '')
      .trim();
    if (/^[a-z0-9.-]+$/i.test(decoded) && decoded.includes('.')) {
      return `https://${decoded}`;
    }
  } catch {
    return null;
  }
  return null;
}

function resolveOrigin(rawUrl) {
  if (!rawUrl || typeof rawUrl !== 'string') return null;
  try {
    return new URL(rawUrl.trim()).origin;
  } catch {
    return null;
  }
}

function buildContentSecurityPolicy() {
  const clerkFapiOrigin = resolveClerkFapiOrigin(process.env.NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY);
  const apiOrigin = resolveOrigin(process.env.NEXT_PUBLIC_API_URL);
  const isDev = process.env.NODE_ENV !== 'production';

  const scriptSrc = [
    "'self'",
    "'unsafe-inline'",
    ...(isDev ? ["'unsafe-eval'"] : []),
    ...(clerkFapiOrigin ? [clerkFapiOrigin] : []),
    'https://*.clerk.accounts.dev',
    'https://challenges.cloudflare.com',
    'https://*.protect.clerk.com',
  ];

  const connectSrc = [
    "'self'",
    ...(clerkFapiOrigin ? [clerkFapiOrigin] : []),
    'https://*.clerk.accounts.dev',
    'https://*.protect.clerk.com:*',
    'https://clerk-telemetry.com',
    'https://*.clerk-telemetry.com',
    ...(apiOrigin ? [apiOrigin] : []),
  ];

  return [
    "default-src 'self'",
    `script-src ${scriptSrc.join(' ')}`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob: https://image.tmdb.org https://img.clerk.com",
    "font-src 'self' data:",
    `connect-src ${connectSrc.join(' ')}`,
    "worker-src 'self' blob:",
    "frame-src 'self' https://challenges.cloudflare.com https://*.protect.clerk.com",
    "frame-ancestors 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "object-src 'none'",
  ].join('; ');
}

const nextConfig = {
  output: "standalone",
  // Fuente única de la versión del frontend: `package.json`. Antes había TRES
  // valores vivos a la vez — "V2.1.0_PROD" a pelo en la consola derecha,
  // "v3.0.0" dentro de los mensajes i18n (donde no pinta nada: era idéntico en
  // los dos idiomas, o sea un dato, no una traducción) y "1.0.0" en la API.
  env: {
    NEXT_PUBLIC_APP_VERSION: require("./package.json").version,
  },
  images: {
    loader: 'custom',
    loaderFile: './lib/tmdb-image-loader.ts',
    remotePatterns: [
      {
        protocol: 'https',
        hostname: 'image.tmdb.org',
        pathname: '/t/p/**',
      },
    ],
  },
  // Its own page until 2026-12-25; the landing does the same and more.
  async redirects() {
    return [{ source: '/try/magic', destination: '/', permanent: true }];
  },
  // API Proxy — accepts either base URL (http://backend:8000) or full rewrite
  // target (http://backend:8000/api/:path*) so runtime & build env vars never disagree.
  async rewrites() {
    const raw = (process.env.BACKEND_URL || 'http://backend:8000').trim();
    const base = raw.replace(/\/api\/:path\*\/?$/, '').replace(/\/+$/, '');
    return [
      {
        source: '/api/:path*',
        destination: `${base}/api/:path*`,
      },
    ];
  },

  // Security headers
  async headers() {
    return [
      {
        source: '/:path*',
        headers: [
          { key: 'X-Frame-Options', value: 'DENY' },
          { key: 'X-Content-Type-Options', value: 'nosniff' },
          { key: 'Referrer-Policy', value: 'strict-origin-when-cross-origin' },
          {
            key: 'Strict-Transport-Security',
            value: 'max-age=31536000; includeSubDomains; preload',
          },
          {
            key: 'Permissions-Policy',
            value:
              'camera=(), microphone=(), geolocation=(), payment=(), usb=(), magnetometer=(), gyroscope=(), accelerometer=()',
          },
          {
            key: 'Content-Security-Policy',
            value: buildContentSecurityPolicy(),
          },
        ],
      },
    ];
  },
};

module.exports = nextConfig;
