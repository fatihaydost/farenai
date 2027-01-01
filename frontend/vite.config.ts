import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, type ProxyOptions } from "vite";

interface ProxyResponseLike {
  readonly complete?: boolean;
  readonly readableEnded?: boolean;
  on(event: "aborted" | "close" | "error", listener: () => void): unknown;
}

interface DownstreamResponseLike {
  readonly headersSent: boolean;
  readonly writableEnded: boolean;
  writeHead(statusCode: number): unknown;
  end(): unknown;
}

interface ProxyEventEmitterLike {
  on(
    event: "proxyRes",
    listener: (
      proxyRes: ProxyResponseLike,
      req: unknown,
      res: DownstreamResponseLike,
    ) => void,
  ): unknown;
  on(
    event: "error",
    listener: (
      err: Error,
      req: unknown,
      res: DownstreamResponseLike | Record<string, unknown>,
    ) => void,
  ): unknown;
}

function isDownstreamResponse(
  res: DownstreamResponseLike | Record<string, unknown>,
): res is DownstreamResponseLike {
  return (
    typeof res === "object" &&
    res !== null &&
    "writableEnded" in res &&
    "headersSent" in res &&
    "writeHead" in res &&
    typeof res.writeHead === "function" &&
    "end" in res &&
    typeof res.end === "function"
  );
}

const apiProxy: Record<string, ProxyOptions> = {
  "/api": {
    target: "http://127.0.0.1:8000",
    changeOrigin: false,
    configure(proxy) {
      const emitter = proxy as unknown as ProxyEventEmitterLike;
      emitter.on("proxyRes", (proxyRes, _req, res) => {
        const endDownstream = () => {
          if (!res.writableEnded) {
            res.end();
          }
        };
        proxyRes.on("aborted", endDownstream);
        proxyRes.on("error", endDownstream);
        proxyRes.on("close", () => {
          if (!proxyRes.complete || proxyRes.readableEnded) {
            endDownstream();
          }
        });
      });
      emitter.on("error", (_err, _req, res) => {
        if (isDownstreamResponse(res) && !res.writableEnded) {
          if (!res.headersSent) {
            res.writeHead(502);
          }
          res.end();
        }
      });
    },
  },
};

export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: {
    rolldownOptions: {
      output: {
        manualChunks(id) {
          if (id.includes("node_modules/react")) {
            return "react-vendor";
          }
          return undefined;
        },
      },
    },
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: apiProxy,
  },
  preview: {
    host: "127.0.0.1",
    port: 5173,
    proxy: apiProxy,
  },
});
