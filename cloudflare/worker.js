const ORIGIN = "https://nba-props-scanner.onrender.com";
const READY_COOKIE = "npa_origin_ready";
const READY_TTL_SECONDS = 10;

function hasReadyCookie(request) {
  const cookie = request.headers.get("Cookie") || "";
  return cookie.split(";").some((part) => part.trim() === READY_COOKIE + "=1");
}

function loadingPage() {
  const html = `<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#090d16">
  <meta name="robots" content="noindex,nofollow">
  <title>NBA Props Analytics</title>
  <style>
    * { box-sizing: border-box; }
    html, body { min-height: 100%; margin: 0; }
    body {
      min-height: 100vh; min-height: 100dvh; display: grid; place-items: center;
      padding: 24px; color: #f3f4f6; text-align: center;
      font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: radial-gradient(circle at 50% 38%, rgba(16,185,129,.14), transparent 38%), #090d16;
    }
    main {
      width: 100%; max-width: 360px; padding: 32px 24px;
      border: 1px solid #263244; border-radius: 20px;
      background: rgba(17,24,39,.88); box-shadow: 0 24px 70px rgba(0,0,0,.3);
    }
    .mark {
      display: grid; place-items: center; width: 58px; height: 58px; margin: 0 auto 18px;
      border: 1px solid rgba(52,211,153,.35); border-radius: 17px;
      background: rgba(16,185,129,.12); color: #6ee7b7; font-size: 29px;
    }
    h1 { margin: 0; color: #fff; font-size: 19px; font-weight: 850; letter-spacing: -.35px; }
    h1 span { color: #34d399; font-weight: 550; }
    p { margin: 12px 0 0; color: #a1a1aa; font-size: 13px; line-height: 1.6; }
    .spinner {
      width: 25px; height: 25px; margin: 24px auto 0; border: 2px solid rgba(52,211,153,.2);
      border-top-color: #34d399; border-radius: 50%; animation: spin .8s linear infinite;
    }
    #status { min-height: 18px; margin-top: 13px; color: #71717a; font-size: 11px; }
    @keyframes spin { to { transform: rotate(360deg); } }
    @media (prefers-reduced-motion: reduce) { .spinner { animation: none; } }
  </style>
</head>
<body>
  <main role="status" aria-live="polite">
    <div class="mark" aria-hidden="true">🏀</div>
    <h1>NBA Props <span>Analytics</span></h1>
    <p>Estamos preparando sua experiência...</p>
    <div class="spinner" aria-hidden="true"></div>
    <div id="status">Conectando à plataforma</div>
  </main>
  <script>
    (async function waitForPlatform() {
      const status = document.getElementById("status");
      let attempt = 0;
      while (true) {
        attempt += 1;
        try {
          const response = await fetch("/__npa_wake", {
            method: "GET",
            cache: "no-store",
            credentials: "same-origin",
            headers: { "Accept": "application/json" }
          });
          if (response.ok) {
            status.textContent = "Tudo pronto. Abrindo a plataforma...";
            window.location.reload();
            return;
          }
          status.textContent = "Aguarde só mais um instante...";
        } catch (_) {
          status.textContent = "Estamos concluindo a conexão...";
        }
        await new Promise((resolve) => setTimeout(resolve, Math.min(2500 + attempt * 500, 6000)));
      }
    })();
  </script>
</body>
</html>`;
  return new Response(html, {
    status: 200,
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store, no-cache, must-revalidate",
      "X-Content-Type-Options": "nosniff",
      "Referrer-Policy": "same-origin",
    },
  });
}

async function isHealthyApplicationResponse(response) {
  if (!response.ok) return false;
  try {
    const contentType = response.headers.get("content-type") || "";
    if (!contentType.toLowerCase().includes("application/json")) return false;
    const payload = await response.clone().json();
    return payload.status === "ok" && payload.service === "NBA Props Scanner";
  } catch (_) {
    return false;
  }
}

async function wakeOrigin() {
  const response = await fetch(ORIGIN + "/health", {
    method: "GET",
    headers: { "Accept": "application/json", "Cache-Control": "no-cache" },
    redirect: "manual",
  });
  if (!(await isHealthyApplicationResponse(response))) {
    return new Response(null, {
      status: 503,
      headers: { "Cache-Control": "no-store", "Retry-After": "3" },
    });
  }
  return new Response("ready", {
    status: 200,
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "no-store",
      "Set-Cookie": READY_COOKIE + "=1; Max-Age=" + READY_TTL_SECONDS + "; Path=/; Secure; HttpOnly; SameSite=Lax",
    },
  });
}

// Cloudflare Cron Trigger calls this periodically so the Render Free instance
// receives traffic before its 15-minute inactivity window expires.
async function keepRenderAwake() {
  try {
    const response = await fetch(ORIGIN + "/health", {
      method: "GET",
      headers: { "Accept": "application/json", "Cache-Control": "no-cache" },
      redirect: "manual",
    });
    return await isHealthyApplicationResponse(response);
  } catch (_) {
    return false;
  }
}

async function isOriginReady(timeoutMs = 1500) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(ORIGIN + "/health", {
      method: "GET",
      headers: { "Accept": "application/json", "Cache-Control": "no-cache" },
      redirect: "manual",
      signal: controller.signal,
    });
    return await isHealthyApplicationResponse(response);
  } catch (_) {
    return false;
  } finally {
    clearTimeout(timeout);
  }
}

async function proxyToRender(request, markOriginReady = false) {
  const incoming = new URL(request.url);
  const target = new URL(incoming.pathname + incoming.search, ORIGIN);
  const headers = new Headers(request.headers);
  headers.delete("Host");

  const upstreamRequest = new Request(target.toString(), {
    method: request.method,
    headers,
    body: request.method === "GET" || request.method === "HEAD" ? undefined : request.body,
    redirect: "manual",
  });
  const response = await fetch(upstreamRequest);

  if (!markOriginReady) return response;

  const responseHeaders = new Headers(response.headers);
  responseHeaders.append(
    "Set-Cookie",
    READY_COOKIE + "=1; Max-Age=" + READY_TTL_SECONDS + "; Path=/; Secure; HttpOnly; SameSite=Lax"
  );
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers: responseHeaders,
  });
}

export default {
  async scheduled(_controller, _env, ctx) {
    ctx.waitUntil(keepRenderAwake().then((healthy) => {
      if (healthy) {
        console.log("Render keep-alive successful.");
      } else {
        console.warn("Render keep-alive did not receive a healthy response.");
      }
    }));
  },

  async fetch(request) {
    const url = new URL(request.url);

    if (url.pathname === "/__npa_wake" && request.method === "GET") {
      try {
        return await wakeOrigin();
      } catch (_) {
        return new Response(null, {
          status: 503,
          headers: { "Cache-Control": "no-store", "Retry-After": "3" },
        });
      }
    }

    // Protect every browser HTML navigation, including public SEO pages.
    // API calls and static assets keep their existing proxy behavior.
    const isHtmlNavigation = request.method === "GET"
      && (request.headers.get("Accept") || "").includes("text/html");

    // If Render is already awake, pass the page request through directly.
    // Otherwise show the branded waiting screen until /health responds.
    if (isHtmlNavigation && !hasReadyCookie(request)) {
      const ready = await isOriginReady();
      if (!ready) return loadingPage();
      try {
        return await proxyToRender(request, true);
      } catch (_) {
        return loadingPage();
      }
    }

    try {
      return await proxyToRender(request);
    } catch (_) {
      // Do not expose Render/edge diagnostics on any browser page navigation.
      if (isHtmlNavigation) return loadingPage();
      return new Response("Serviço temporariamente indisponível.", {
        status: 503,
        headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" },
      });
    }
  },
};
