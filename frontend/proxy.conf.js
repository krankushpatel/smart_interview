const BACKEND_HTTP = "http://localhost:7500";
const BACKEND_WS = "ws://localhost:7500";
const baseHttpOpts = {
  target: BACKEND_HTTP,
  secure: false,
  changeOrigin: true,
  timeout: 30000,
  proxyTimeout: 30000,
};

module.exports = {
  "/auth": { ...baseHttpOpts },
  "/demo": { ...baseHttpOpts },
  "/student": {
    ...baseHttpOpts,
    bypass: function (req) {
      if (req.headers.accept && req.headers.accept.indexOf("html") !== -1) {
        return "/index.html";
      }
    },
  },
  "/meetings/ws": {
    target: BACKEND_WS,
    ws: true,
    secure: false,
    changeOrigin: true,
    timeout: 0,
    proxyTimeout: 0,
  },
  "/meetings": { ...baseHttpOpts },
  "/face-lib": { ...baseHttpOpts },
  "/face-models": { ...baseHttpOpts },
  "/api/admin": { ...baseHttpOpts },
  "/api/super-admin": { ...baseHttpOpts },
  "/config": { ...baseHttpOpts },
  "/health": { ...baseHttpOpts },
  "/uploads": { ...baseHttpOpts },
  "/ws": {
    target: BACKEND_WS,
    ws: true,
    secure: false,
    changeOrigin: true,
    timeout: 0,
    proxyTimeout: 0,
  },
};
