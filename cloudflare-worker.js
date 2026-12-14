/**
 * Free relay for Telegram Bot API (api.telegram.org) when it is blocked by
 * your ISP. Deploy as a Cloudflare Worker (see README.md), then put the
 * worker URL into .env as TELEGRAM_API_BASE=https://<name>.<you>.workers.dev
 *
 * Only Bot API paths are forwarded; request body/headers are streamed
 * through, so file uploads (up to 50 MB) work.
 */
export default {
  async fetch(request) {
    const url = new URL(request.url);
    const allowed =
      url.pathname.startsWith("/bot") || url.pathname.startsWith("/file/bot");
    if (!allowed) {
      return new Response("Only Telegram Bot API paths are allowed", {
        status: 403,
      });
    }

    const target = "https://api.telegram.org" + url.pathname + url.search;
    return fetch(target, {
      method: request.method,
      headers: request.headers,
      body: request.body,
      redirect: "manual",
    });
  },
};
