import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const source = await readFile(new URL("./worker.js", import.meta.url), "utf8");
const moduleUrl = "data:text/javascript;base64," + Buffer.from(source).toString("base64");
const { default: worker } = await import(moduleUrl);

const originalFetch = globalThis.fetch;

test("serves an HTML page directly when Render health is already OK", async () => {
  const calls = [];
  globalThis.fetch = async (input) => {
    const url = input instanceof Request ? input.url : String(input);
    calls.push(url);
    if (url.endsWith("/health")) {
      return new Response(JSON.stringify({ status: "ok", service: "NBA Props Scanner" }), { status: 200, headers: { "Content-Type": "application/json" } });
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

test("does not treat an HTTP 200 Render startup page as a healthy application", async () => {
  globalThis.fetch = async () => new Response("<html>Render is starting</html>", {
    status: 200,
    headers: { "Content-Type": "text/html; charset=utf-8" },
  });
  try {
    const response = await worker.fetch(new Request("https://test.example/auditoria-estatisticas-nba/", {
      headers: { Accept: "text/html" },
    }));
    const html = await response.text();
    assert.equal(response.status, 200);
    assert.match(html, /Estamos preparando sua experiência/);
    assert.doesNotMatch(html, /Render is starting/);
  } finally { globalThis.fetch = originalFetch; }
});

test("does not treat unrelated JSON with HTTP 200 as a healthy application", async () => {
  globalThis.fetch = async () => new Response(JSON.stringify({ status: "ok", service: "Render" }), {
    status: 200, headers: { "Content-Type": "application/json" },
  });
  try {
    const response = await worker.fetch(new Request("https://test.example/", {
      headers: { Accept: "text/html" },
    }));
    assert.match(await response.text(), /Estamos preparando sua experiência/);
  } finally { globalThis.fetch = originalFetch; }
});

test("serves the branded waiting screen for an HTML page when Render health is unavailable", async () => {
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

test("non-HTML routes continue to proxy without showing the waiting screen", async () => {
  globalThis.fetch = async () => new Response("ROBOTS_CONTENT", { status: 200 });

  try {
    const response = await worker.fetch(new Request("https://test.example/robots.txt"));
    assert.equal(response.status, 200);
    assert.equal(await response.text(), "ROBOTS_CONTENT");
  } finally {
    globalThis.fetch = originalFetch;
  }
});


test("serves the branded waiting screen for a public SEO page while Render is asleep", async () => {
  globalThis.fetch = async () => new Response("unavailable", { status: 503 });

  try {
    const response = await worker.fetch(new Request("https://test.example/auditoria-estatisticas-nba/", {
      headers: { Accept: "text/html" },
    }));
    const html = await response.text();
    assert.equal(response.status, 200);
    assert.match(html, /NBA Props/);
    assert.match(html, /Estamos preparando sua experiência/);
    assert.doesNotMatch(html, /RENDER|APP_HOME/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("proxies a public SEO page directly and sets the ready cookie when Render is awake", async () => {
  const calls = [];
  globalThis.fetch = async (input) => {
    const url = input instanceof Request ? input.url : String(input);
    calls.push(url);
    if (url.endsWith("/health")) {
      return new Response(JSON.stringify({ status: "ok", service: "NBA Props Scanner" }), { status: 200, headers: { "Content-Type": "application/json" } });
    }
    return new Response("<html>SEO_PAGE</html>", {
      status: 200,
      headers: { "Content-Type": "text/html; charset=utf-8" },
    });
  };

  try {
    const response = await worker.fetch(new Request("https://test.example/auditoria-estatisticas-nba/", {
      headers: { Accept: "text/html" },
    }));
    assert.equal(response.status, 200);
    assert.match(await response.text(), /SEO_PAGE/);
    assert.match(response.headers.get("set-cookie") || "", /npa_origin_ready=1/);
    assert.ok(calls.some((url) => url.endsWith("/health")));
    assert.ok(calls.some((url) => url.endsWith("/auditoria-estatisticas-nba/")));
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("returns the branded waiting screen if an HTML page proxy fails", async () => {
  globalThis.fetch = async (input) => {
    const url = input instanceof Request ? input.url : String(input);
    if (url.endsWith("/health")) {
      return new Response(JSON.stringify({ status: "ok", service: "NBA Props Scanner" }), { status: 200, headers: { "Content-Type": "application/json" } });
    }
    throw new Error("origin connection failed");
  };

  try {
    const response = await worker.fetch(new Request("https://test.example/contexto-defensivo-nba/", {
      headers: { Accept: "text/html" },
    }));
    assert.equal(response.status, 200);
    assert.match(await response.text(), /Estamos preparando sua experiência/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});


test("scheduled keep-alive requests Render health", async () => {
  const calls = [];
  let scheduledTask;
  globalThis.fetch = async (input) => {
    const url = input instanceof Request ? input.url : String(input);
    calls.push(url);
    return new Response(JSON.stringify({ status: "ok", service: "NBA Props Scanner" }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };

  try {
    worker.scheduled({}, {}, {
      waitUntil(promise) { scheduledTask = promise; },
    });
    await scheduledTask;
    assert.deepEqual(calls, ["https://nba-props-scanner.onrender.com/health"]);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("scheduled keep-alive safely handles an unavailable Render origin", async () => {
  let scheduledTask;
  globalThis.fetch = async () => {
    throw new Error("origin unavailable");
  };

  try {
    worker.scheduled({}, {}, {
      waitUntil(promise) { scheduledTask = promise; },
    });
    await assert.doesNotReject(scheduledTask);
  } finally {
    globalThis.fetch = originalFetch;
  }
});
