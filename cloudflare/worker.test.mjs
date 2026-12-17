import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const source = await readFile(new URL("./worker.js", import.meta.url), "utf8");
const moduleUrl = "data:text/javascript;base64," + Buffer.from(source).toString("base64");
const { default: worker } = await import(moduleUrl);

const originalFetch = globalThis.fetch;

test("serves the app directly when Render health is already OK", async () => {
  const calls = [];
  globalThis.fetch = async (input) => {
    const url = input instanceof Request ? input.url : String(input);
    calls.push(url);
    if (url.endsWith("/health")) {
      return new Response(JSON.stringify({ status: "ok" }), { status: 200 });
    }
    return new Response("<html>APP_HOME</html>", {
      status: 200,
      headers: { "Content-Type": "text/html; charset=utf-8" },
    });
  };

  try {
    const response = await worker.fetch(new Request("https://test.example/", {
      headers: { Accept: "text/html" },
    }));
    assert.equal(response.status, 200);
    assert.match(await response.text(), /APP_HOME/);
    assert.match(response.headers.get("set-cookie") || "", /npa_origin_ready=1/);
    assert.equal(calls.length, 2);
    assert.ok(calls[0].endsWith("/health"));
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("serves the branded waiting screen when Render health is unavailable", async () => {
  globalThis.fetch = async () => new Response("unavailable", { status: 503 });

  try {
    const response = await worker.fetch(new Request("https://test.example/", {
      headers: { Accept: "text/html" },
    }));
    const html = await response.text();
    assert.equal(response.status, 200);
    assert.match(html, /NBA Props/);
    assert.match(html, /Estamos preparando sua experiência/);
    assert.doesNotMatch(html, /APP_HOME/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("wake endpoint reports unavailable origin without caching", async () => {
  globalThis.fetch = async () => new Response("unavailable", { status: 503 });

  try {
    const response = await worker.fetch(new Request("https://test.example/__npa_wake"));
    assert.equal(response.status, 503);
    assert.equal(response.headers.get("cache-control"), "no-store");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("non-entry routes continue to proxy without showing the waiting screen", async () => {
  globalThis.fetch = async () => new Response("ROBOTS_CONTENT", { status: 200 });

  try {
    const response = await worker.fetch(new Request("https://test.example/robots.txt"));
    assert.equal(response.status, 200);
    assert.equal(await response.text(), "ROBOTS_CONTENT");
  } finally {
    globalThis.fetch = originalFetch;
  }
});
