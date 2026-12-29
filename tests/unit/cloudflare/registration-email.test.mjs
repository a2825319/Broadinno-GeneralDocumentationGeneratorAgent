import assert from "node:assert/strict";
import test from "node:test";
import { sendRegistrationEmail } from "../../../cloudflare/registration-email.mjs";

const origin = "https://demo.broadinno.com.tw";
const token = "ab_-".repeat(16);
const input = { email: "member+demo@example.com", token, ttlSeconds: 86400 };
function request(body, path = "/send") {
  return new Request("http://broadinno-email.internal" + path, {
    method: "POST", body: JSON.stringify(body),
  });
}

test("fixed sender, recipient and trusted verification URL in both mail formats", async () => {
  let message;
  const env = {
    MEMBERSHIP_PUBLIC_ORIGIN: origin,
    EMAIL: { async send(data) { message = data; return { messageId: "id" }; } },
  };
  const result = await sendRegistrationEmail(request({ ...input, url: "https://other.example" }), env);
  assert.deepEqual(await result.json(), { messageId: "id" });
  assert.equal(message.to, input.email);
  assert.equal(message.from, "noreply@notify.broadinno.com.tw");
  for (const body of [message.text, message.html]) {
    assert.ok(body.includes(origin + "/verify-email#token=" + token));
    assert.ok(body.includes("24 小時"));
    assert.ok(!body.includes("other.example"));
  }
});

test("invalid inputs and insecure configuration never send", async () => {
  let attempts = 0;
  const env = { MEMBERSHIP_PUBLIC_ORIGIN: origin, EMAIL: { send() { attempts++; } } };
  for (const bad of [{ token: "short" }, { email: "a@example.org\r\nBcc: b@example.org" }, { ttlSeconds: -1 }]) {
    assert.equal((await sendRegistrationEmail(request({ ...input, ...bad }), env)).status, 400);
  }
  assert.equal((await sendRegistrationEmail(request(input, "/other"), env)).status, 404);
  env.MEMBERSHIP_PUBLIC_ORIGIN = "http://example.com";
  assert.equal((await sendRegistrationEmail(request(input), env)).status, 503);
  assert.equal(attempts, 0);
});

test("provider failures do not echo secrets", async () => {
  const env = { MEMBERSHIP_PUBLIC_ORIGIN: origin, EMAIL: { send() { throw new Error(token); } } };
  const result = await sendRegistrationEmail(request(input), env);
  assert.equal(result.status, 502);
  assert.equal(await result.text(), "");
});
