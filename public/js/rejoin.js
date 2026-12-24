// Remembers which room this tab is in, so a refresh can return to it.
// sessionStorage is per tab: two tabs are two players, never one shared seat.

const KEY = "inkbound-room";

export function rememberRoom({ code, seat }) {
  sessionStorage.setItem(KEY, JSON.stringify({ code, seat }));
}

export function recallRoom() {
  try {
    const { code, seat } = JSON.parse(sessionStorage.getItem(KEY));
    return code && seat ? { code, seat } : null;
  } catch {
    return null;
  }
}

export function forgetRoom() {
  sessionStorage.removeItem(KEY);
}

// 1s, 2s, 4s… up to 30s, spread out so a whole room does not return at once
export function retryDelay(attempt, random = Math.random()) {
  return Math.min(1000 * 2 ** attempt, 30000) * (0.75 + random / 4);
}
