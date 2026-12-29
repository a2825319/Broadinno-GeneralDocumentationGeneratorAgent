import { DurableObject, WorkerEntrypoint } from "cloudflare:workers";

import { sendRegistrationEmail } from "./registration-email.mjs";

const EMAIL_HOST = "broadinno-email.internal";

export class RegistrationEmailHandler extends WorkerEntrypoint {
  async fetch(request) {
    return sendRegistrationEmail(request, this.env);
  }
}

const PORT = 8080;
const CONTAINER_IDLE_MS = 2 * 60 * 1000;
const D1_HOST = "broadinno-d1.internal";
const REQUEST_TIMING_HEADER = "X-Request-Timing-ID";

// Never log the D1 exception itself. It may contain SQL or bound values.
function d1ErrorCode(message) {
  if (/no such table/i.test(message)) return "missing_table";
  if (/no such column|has no column named/i.test(message)) return "missing_column";
  if (/too many sql variables/i.test(message)) return "too_many_parameters";
  if (/too (?:big|large|long)|SQLITE_TOOBIG/i.test(message)) return "size_limit";
  if (/timed? ?out/i.test(message)) return "timeout";
  if (/overloaded|SQLITE_BUSY|database is locked/i.test(message)) return "busy";
  if (/syntax error/i.test(message)) return "sql_syntax";
  return "query_failed";
}

export class D1QueryHandler extends WorkerEntrypoint {
  async fetch(request) {
    if (request.method !== "POST" || new URL(request.url).pathname !== "/query") {
      return new Response(null, { status: 404 });
    }
    const { statements } = await request.json();
    const startedAt = performance.now();
    let results;
    let status = 502;
    let errorCode;
    try {
      results = await this.env.DB.batch(
        statements.map(({ sql, params }) => this.env.DB.prepare(sql).bind(...params)),
      );
      const response = Response.json({ results });
      status = response.status;
      return response;
    } catch (error) {
      const message = String(error);
      if (message.includes("d1_write_revision_matches")) {
        status = 409;
        return Response.json({ code: "write_conflict" }, { status });
      }
      if (/constraint failed|constraint violation/i.test(message)) {
        status = 409;
        return Response.json({ code: "integrity_error" }, { status });
      }
      errorCode = d1ErrorCode(message);
      return Response.json({ code: "query_failed" }, { status });
    } finally {
      const durationMs = performance.now() - startedAt;
      const metadata = results?.[0]?.meta;
      const sqlTimings = results?.map(({ meta }) => meta?.timings?.sql_duration_ms ?? meta?.duration);
      const log = {
        event: "d1_binding",
        error_code: errorCode,
        request_id: request.headers.get(REQUEST_TIMING_HEADER),
        d1_call_id: request.headers.get("X-D1-Call-ID"),
        status,
        duration_ms: durationMs,
        statement_count: statements?.length ?? null,
        sql_duration_ms: sqlTimings?.length && sqlTimings.every(Number.isFinite)
          ? Number(sqlTimings.reduce((sum, value) => sum + value, 0).toFixed(3))
          : null,
        d1_region: metadata?.served_by_region ?? null,
        d1_colo: metadata?.served_by_colo ?? null,
        d1_primary: metadata?.served_by_primary ?? null,
        d1_total_attempts: metadata?.total_attempts ?? null,
      };
      if (status >= 500) console.error(log);
      else console.log(log);
    }
  }
}

export class ReportContainer extends DurableObject {
  startup;

  async fetch(request) {
    const start = performance.now();
    const requestId = request.headers.get(REQUEST_TIMING_HEADER);
    const container = this.ctx.container;
    const containerWasRunning = container.running;
    const sharedReadinessCheck = this.startup !== undefined;
    const url = new URL(request.url);
    let probeCount = null;
    let readyAt = null;
    let response;
    try {
      this.startup ??= this.startAndWaitForPort(container, requestId).finally(() => {
        this.startup = undefined;
      });
      probeCount = await this.startup;
      readyAt = performance.now();

      url.protocol = "http:";
      url.host = "container";
      const forwarded = new Request(url, request);
      forwarded.headers.delete("host");
      response = await container.getTcpPort(PORT).fetch(forwarded);
      return response;
    } finally {
      const end = performance.now();
      console.log({
        event: "container_forward",
        request_id: requestId,
        durable_object_id: this.ctx.id.toString(),
        method: request.method,
        path: url.pathname,
        status: response?.status ?? null,
        duration_ms: end - start,
        readiness_ms: (readyAt ?? end) - start,
        forward_ms: readyAt === null ? null : end - readyAt,
        health_probe_count: probeCount,
        container_was_running: containerWasRunning,
        shared_readiness_check: sharedReadinessCheck,
      });
    }
  }

  async startAndWaitForPort(container, requestId) {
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
      await container.interceptOutboundHttp(EMAIL_HOST, this.ctx.exports.RegistrationEmailHandler);
      container.start({
        image: container.images.base,
        instance: "standard-2",
        enableInternet: true,
        env: {
          ...databaseEnv,
          REGISTRATION_EMAIL_URL: `http://${EMAIL_HOST}/send`,
          ...(requestId && { STARTUP_REQUEST_TIMING_ID: requestId }),
          REPORT_GENERATOR_ENABLED: this.env.REPORT_GENERATOR_ENABLED || "TRUE",
          OPENAI_API_KEY: this.env.OPENAI_API_KEY || "",
          ...(this.env.OPENAI_MODEL_NAME && { OPENAI_MODEL_NAME: this.env.OPENAI_MODEL_NAME }),
          MEMBERSHIP_JWT_SECRET: this.env.MEMBERSHIP_JWT_SECRET,
          TURNSTILE_SITE_KEY: this.env.TURNSTILE_SITE_KEY || "",
          TURNSTILE_SECRET_KEY: this.env.TURNSTILE_SECRET_KEY || "",
          TURNSTILE_LOCAL_TEST: "false",
          MEMBERSHIP_REGISTRATION_ENABLED: this.env.MEMBERSHIP_REGISTRATION_ENABLED || "TRUE",
          MEMBERSHIP_BOOTSTRAP_ADMIN_PASSWORD: this.env.MEMBERSHIP_BOOTSTRAP_ADMIN_PASSWORD,
          CORS_ALLOW_ORIGINS: this.env.CORS_ALLOW_ORIGINS,
        },
      });
    }

    await container.setInactivityTimeout(CONTAINER_IDLE_MS);
    const port = container.getTcpPort(PORT);
    const deadline = Date.now() + 45_000;
    let probeCount = 0;
    while (Date.now() < deadline) {
      probeCount += 1;
      try {
        const response = await port.fetch("http://container/health", {
          signal: AbortSignal.timeout(1_000),
        });
        await response.body?.cancel();
        if (response.ok) return probeCount;
      } catch {
        // The server may still be applying database migrations during startup.
      }
      await scheduler.wait(250);
    }
    throw new Error("FastAPI did not become ready on port 8080");
  }
}

export default {
  async fetch(request, env) {
    const startedAt = performance.now();
    const requestId = crypto.randomUUID();
    const instance = env.REPORT_GENERATOR_ENABLED === "FALSE" ? "membership" : "reports";
    const isD1 = env.DATABASE_MODE === "d1";
    // Location hints are considered only when a Durable Object is first created.
    const containerName = isD1 ? `${instance}-apac` : instance;
    const forwarded = new Request(request);
    forwarded.headers.set(REQUEST_TIMING_HEADER, requestId);
    let response;
    try {
      response = await env.REPORT_CONTAINER
        .getByName(containerName, isD1 ? { locationHint: "apac" } : undefined)
        .fetch(forwarded);
      const outgoing = new Response(response.body, response);
      outgoing.headers.set(REQUEST_TIMING_HEADER, requestId);
      return outgoing;
    } finally {
      console.log({
        event: "worker_request",
        request_id: requestId,
        ray_id: request.headers.get("cf-ray"),
        ingress_colo: request.cf?.colo ?? null,
        method: request.method,
        path: new URL(request.url).pathname,
        status: response?.status ?? null,
        duration_ms: performance.now() - startedAt,
      });
    }
  },
};
