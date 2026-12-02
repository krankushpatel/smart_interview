module.exports = {
  "/auth": { target: "http://localhost:7500", secure: false, changeOrigin: true },
  "/demo": { target: "http://localhost:7500", secure: false, changeOrigin: true },
  "/student": {
    target: "http://localhost:7500",
    secure: false,
    changeOrigin: true,
    bypass: function (req) {
      if (req.headers.accept && req.headers.accept.indexOf("html") !== -1) {
        return "/index.html";
      }
    },
  },
  "/meetings": { target: "http://localhost:7500", secure: false, changeOrigin: true },
  "/face-lib": { target: "http://localhost:7500", secure: false, changeOrigin: true },
  "/face-models": { target: "http://localhost:7500", secure: false, changeOrigin: true },
  "/api/admin": { target: "http://localhost:7500", secure: false, changeOrigin: true },
  "/api/super-admin": { target: "http://localhost:7500", secure: false, changeOrigin: true },
  "/config": { target: "http://localhost:7500", secure: false, changeOrigin: true },
  "/health": { target: "http://localhost:7500", secure: false, changeOrigin: true },
  "/uploads": { target: "http://localhost:7500", secure: false, changeOrigin: true },
  "/ws": { target: "ws://localhost:7500", ws: true, secure: false, changeOrigin: true },
};
