// The one place that talks to the server. Sends the CSRF token and turns failures into errors.

export const session = { user: null, policy: null };

let csrf = "";
let sessionLost = () => {};

export function onSessionLost(handler) {
  sessionLost = handler;
}

async function send(method, url, body) {
  const headers = { Accept: "application/json" };
  if (method !== "GET") headers["X-CSRF-Token"] = csrf;
  if (body !== undefined) headers["Content-Type"] = "application/json";

  let response;
  try {
    response = await fetch(url, {
      method,
      headers,
      credentials: "same-origin",
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new Error("Can't reach the server. Check your connection and try again.");
  }

  const data = await response.json().catch(() => null);
  if (data && typeof data.csrf === "string") {
    csrf = data.csrf;
    Object.assign(session, { user: data.user, policy: data.policy });
  }
  if (!response.ok) {
    const error = new Error(data?.error ?? `The request failed (${response.status}).`);
    error.status = response.status;
    throw error;
  }
  return data;
}

export const refreshSession = () => send("GET", "/api/auth/session");

async function request(method, url, body) {
  try {
    return await send(method, url, body);
  } catch (error) {
    // Signed out elsewhere, account disabled, or the cookie expired.
    const signedOut = error.status === 401 && session.user && url !== "/api/auth/login";
    const staleToken = error.status === 403 && error.message.startsWith("Your session has expired");
    if (signedOut || staleToken) {
      await refreshSession().catch(() => {});
      sessionLost();
    }
    throw error;
  }
}

export const get = (url) => request("GET", url);
export const post = (url, body = {}) => request("POST", url, body);
export const patch = (url, body) => request("PATCH", url, body);
export const del = (url) => request("DELETE", url);
