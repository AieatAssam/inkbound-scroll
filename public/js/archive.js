// Finished-scroll archive, backed by the server's Postgres API.
// Only used when the server reports persistence: true (see /api/config);
// in no-database mode the UI that calls these functions is hidden.

async function req(url, options) {
  const r = await fetch(url, options);
  if (!r.ok) throw new Error(`archive request failed: ${r.status}`);
  return r.json();
}

export function saveScroll({ title, history }) {
  return req("/api/scrolls", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title: title || "Untitled Scroll", history }),
  });
}

const DRAWING_RE = /^data:image\/png;base64,[A-Za-z0-9+/]+={0,2}$/;

// Scrolls kept before the server checked them may hold anything: drop
// whatever is not a chapter, and any drawing that is not a plain PNG.
export function tidyScroll(scroll) {
  const chapters = Array.isArray(scroll.history) ? scroll.history : [];
  return {
    ...scroll,
    history: chapters
      .filter((h) => h && typeof h === "object")
      .map((h) => (typeof h.drawing === "string" && DRAWING_RE.test(h.drawing)
        ? h : { ...h, drawing: undefined })),
  };
}

export async function listScrolls() {
  return (await req("/api/scrolls")).map(tidyScroll);
}

export function deleteScroll(id) {
  return req(`/api/scrolls/${id}`, { method: "DELETE" });
}
