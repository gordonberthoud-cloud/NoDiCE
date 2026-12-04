// NoDiCE upload service (Cloudflare Worker + R2).
//
// Accepts one thing: POST /upload with a zip (the user's binary, the labels
// NoDiCE found and a version note) that the user agreed to share. It stores
// each zip once in the R2 bucket bound as BUCKET, named by its SHA-256. It
// cannot list, read or delete anything, so the app needs no secret.

const MAX_BYTES = 4 * 1024 * 1024;   // a 2 MB binary zips to well under this
const PER_IP_PER_HOUR = 30;

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method !== "POST" || url.pathname !== "/upload") {
      return new Response("NoDiCE upload service", { status: 404 });
    }
    if ((request.headers.get("Content-Type") || "") !== "application/zip") {
      return new Response("expected application/zip", { status: 415 });
    }
    const declared = Number(request.headers.get("Content-Length") || 0);
    if (declared > MAX_BYTES) return new Response("too big", { status: 413 });

    // Light flood protection: count uploads per IP per hour in the bucket itself.
    const ip = request.headers.get("CF-Connecting-IP") || "unknown";
    const hour = new Date().toISOString().slice(0, 13);
    const counterKey = `_rate/${hour}/${ip}`;
    const counter = await env.BUCKET.get(counterKey);
    const n = counter ? Number(await counter.text()) : 0;
    if (n >= PER_IP_PER_HOUR) return new Response("slow down", { status: 429 });
    await env.BUCKET.put(counterKey, String(n + 1));

    const body = await request.arrayBuffer();
    if (body.byteLength === 0 || body.byteLength > MAX_BYTES) {
      return new Response("bad size", { status: 413 });
    }
    const bytes = new Uint8Array(body);
    if (bytes[0] !== 0x50 || bytes[1] !== 0x4b) {          // "PK": a zip file
      return new Response("not a zip", { status: 400 });
    }
    const digest = await crypto.subtle.digest("SHA-256", body);
    const hex = [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
    const key = `uploads/${hex}.zip`;
    if (await env.BUCKET.head(key)) return new Response("already have it", { status: 200 });
    await env.BUCKET.put(key, body, {
      httpMetadata: { contentType: "application/zip" },
      customMetadata: { received: new Date().toISOString(), agent: request.headers.get("User-Agent") || "" },
    });
    return new Response("thanks", { status: 201 });
  },
};
