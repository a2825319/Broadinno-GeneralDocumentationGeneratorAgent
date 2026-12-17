import { DurableObject, WorkerEntrypoint } from "cloudflare:workers";

const PORT = 8080;
const CONTAINER_IDLE_MS = 2 * 60 * 1000;
const D1_HOST = "broadinno-d1.internal";

export class D1QueryHandler extends WorkerEntrypoint {
  async fetch(request) {
    if (request.method !== "POST" || new URL(request.url).pathname !== "/query") {
      return new Response(null, { status: 404 });
    }
    const { statements } = await request.json();
    try {
      const results = await this.env.DB.batch(
        statements.map(({ sql, params }) => this.env.DB.prepare(sql).bind(...params)),
      );
      return Response.json({ results });
    } catch (error) {
      const message = String(error);
      if (message.includes("d1_write_revision_matches")) {
        return Response.json({ code: "write_conflict" }, { status: 409 });
      }
      if (/constraint failed|constraint violation/i.test(message)) {
        return Response.json({ code: "integrity_error" }, { status: 409 });
      }
      console.error("Internal D1 batch failed", error);
      return Response.json({ code: "query_failed" }, { status: 502 });
    }
  }
}

export class ReportContainer extends DurableObject {
  startup;

  async fetch(request) {
    const container = this.ctx.container;
    this.startup ??= this.startAndWaitForPort(container).finally(() => {
      this.startup = undefined;
    });
    await this.startup;

    const url = new URL(request.url);
    url.protocol = "http:";
    url.host = "container";
    const forwarded = new Request(url, request);
    forwarded.headers.delete("host");
    return container.getTcpPort(PORT).fetch(forwarded);
  }

  async startAndWaitForPort(container) {
    if (!container.running) {
      const databaseMode = this.env.DATABASE_MODE || "postgresql";
      const databaseEnv = { DATABASE_MODE: databaseMode };
      if (databaseMode === "d1") {
        if (!this.env.DB) throw new Error("D1 mode requires the DB binding");
        await container.interceptOutboundHttp(D1_HOST, this.ctx.exports.D1QueryHandler);
        databaseEnv.D1_DATABASE_URL = `http://${D1_HOST}/query`;
      } else {
        databaseEnv.DATABASE_URL = this.env.DATABASE_URL;
      }
      container.start({
        image: container.images.base,
        instance: "basic",
        enableInternet: true,
        env: {
          ...databaseEnv,
          REPORT_GENERATOR_ENABLED: this.env.REPORT_GENERATOR_ENABLED || "TRUE",
          OPENAI_API_KEY: this.env.OPENAI_API_KEY || "",
          ...(this.env.OPENAI_MODEL_NAME && { OPENAI_MODEL_NAME: this.env.OPENAI_MODEL_NAME }),
          MEMBERSHIP_JWT_SECRET: this.env.MEMBERSHIP_JWT_SECRET,
          MEMBERSHIP_BOOTSTRAP_ADMIN_PASSWORD: this.env.MEMBERSHIP_BOOTSTRAP_ADMIN_PASSWORD,
          CORS_ALLOW_ORIGINS: this.env.CORS_ALLOW_ORIGINS,
        },
      });
    }

    await container.setInactivityTimeout(CONTAINER_IDLE_MS);
    const port = container.getTcpPort(PORT);
    const deadline = Date.now() + 45_000;
    while (Date.now() < deadline) {
      try {
        const response = await port.fetch("http://container/health", {
          signal: AbortSignal.timeout(1_000),
        });
        await response.body?.cancel();
        if (response.ok) return;
      } catch {
        // The server may still be applying database migrations during startup.
      }
      await scheduler.wait(250);
    }
    throw new Error("FastAPI did not become ready on port 8080");
  }
}

export default {
  fetch(request, env) {
    const instance = env.REPORT_GENERATOR_ENABLED === "FALSE" ? "membership" : "reports";
    return env.REPORT_CONTAINER.getByName(instance).fetch(request);
  },
};
