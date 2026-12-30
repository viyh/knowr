// Requests to the web UI's server, with this browser's sign-in key.

export const KEY = "knowr-sign-in";

export class ApiError extends Error {
  constructor(status, message, data = {}) {
    super(message);
    this.status = status;
    this.data = data;
  }
}

async function send(method, url, body) {
  let response;
  try {
    response = await fetch(url, {
      method,
      headers: { Authorization: `Bearer ${localStorage.getItem(KEY) ?? ""}`, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new ApiError(0, "knowr isn't answering. Is it running?");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new ApiError(response.status, data.error ?? `knowr answered ${response.status}`, data);
  return data;
}

export const signedIn = () => localStorage.getItem(KEY) !== null;
export const forget = () => localStorage.removeItem(KEY);

const path = (...parts) => "/api/" + parts.map(encodeURIComponent).join("/");
const keep = (found) => localStorage.setItem(KEY, found.key);

export const signIn = async (name, password) => keep(await send("POST", "/sign-in", { name, password }));
export const setUp = async (code, name, password) => keep(await send("POST", "/setup", { code, name, password }));
export const changePassword = async (password, next) => keep(await send("POST", path("password"), { password, new: next }));

export async function signOut() {
  await send("POST", path("sign-out"), {}).catch(() => {});
  forget();
}

export async function signOutAll() {
  await send("POST", path("sign-out-all"), {});
  forget();
}

const query = (values) => "?" + new URLSearchParams(values);

export const me = () => send("GET", path("me"));
export const spaces = () => send("GET", path("spaces"));
export const renameSpace = (space, name) => send("POST", path("s", space, "rename"), { name });
export const chooseDefaultSpace = (space) => send("POST", path("default-space"), { space });
export const log = (filters) => send("GET", path("log") + query(filters));
export const logCounts = (filters) => send("GET", path("log", "counts") + query(filters));
export const logged = (id) => send("GET", path("log", id));
export const health = () => send("GET", path("health"));
export const control = (action, body) => send("POST", path("health", action), body);
export const useModel = (name, spaces) => send("POST", path("model"), { model: name, ...(spaces && { spaces }) });
export const useSearchModel = (name) => send("POST", path("search-model"), { model: name });
export const reindex = () => send("POST", path("search-model", "reindex"));
export const retry = (space, change) => send("POST", path("health", "retry"), { space, change });
export const disconnect = (id) => send("POST", path("health", "disconnect"), { id });
export const setups = async () => (await send("GET", path("connect"))).agents;
export const readOnly = (on) => send("POST", path("read-only"), { on });
export const restart = () => send("POST", path("restart"), {});
export const saveKeywords = (space, body) => send("POST", path("s", space, "keywords"), body);
export const settings = (space) => send("GET", path("s", space, "settings"));
export const saveSettings = (space, body) => send("POST", path("s", space, "settings"), body);
export const models = () => send("GET", path("models"));
export const saveModel = (name, body) => send("POST", path("models", name), body);
export const removeModel = (name, version) => send("DELETE", path("models", name) + query({ version }));
export const vacuum = () => send("GET", path("vacuum"));
export const saveVacuum = (body) => send("POST", path("vacuum"), body);
export const addClient = (body) => send("POST", path("clients"), body);
export const changeClient = (id, body) => send("POST", path("clients", id), body);
export const regenerateToken = (id) => send("POST", path("clients", id, "token"), {});
export const removeClient = (id) => send("DELETE", path("clients", id));
export const clients = async () => (await send("GET", path("clients"))).clients;
export const devices = () => send("GET", path("devices"));
export const changeDevice = (id, body) => send("POST", path("devices", id), body);
export const removeDevice = (id) => send("DELETE", path("devices", id));
/** The shared spaces, those that other devices offer, and what each of the user's devices shares with each. */
export const sharing = () => send("GET", path("sharing"));
export const changeSharing = (body) => send("POST", path("sharing"), body);
/** What a shared space would get from pages of a device's. */
export const previewSharing = (pages, device, space) => send("GET", path("sharing", "preview") + query([...pages.map((page) => ["page", page]), ["device", device], ...(space ? [["space", space]] : [])]));
export const newSharedSpace = (body) => send("POST", path("sharing", "spaces"), body);
export const changeSharedSpace = (id, body) => send("POST", path("sharing", "spaces", id), body);
export const removeSharedSpace = (id) => send("DELETE", path("sharing", "spaces", id));
/** Accepts a space that another device offers, or declines or leaves it. */
export const answerOffer = (body) => send("POST", path("sharing", "answer"), body);
/** How many requests to connect are waiting. */
export const requests = async () => (await send("GET", path("requests"))).waiting;
export const lookAt = (body) => send("POST", path("requests"), body);
export const approve = (body) => send("POST", path("requests", "approve"), body);
export const refuse = (code) => send("POST", path("requests", "refuse"), { code });
export const overview = (space) => send("GET", path("s", space, "browse"));
export const used = (space) => send("GET", path("s", space, "used"));
export const page = (space, name) => send("GET", path("s", space, "browse", "page") + query({ path: name }));
export const source = (space, name) => send("GET", path("s", space, "browse", "source") + query({ path: name }));
export const claim = (space, id) => send("GET", path("s", space, "browse", "claims", id));
export const search = (space, text, filters) => send("GET", path("s", space, "browse", "search") + query({ q: text, ...filters }));
export const disputes = async (space) => (await send("GET", path("s", space, "browse", "disputes"))).disputes;
export const archive = (space, target, back = false) => send("POST", path("s", space, "archive"), { target, back });
export const erasing = (space, source) => send("GET", path("s", space, "erase") + query({ source }));
export const erase = (space, source, key) => send("POST", path("s", space, "erase"), { source, key });
export const settle = (space, claim, body) => send("POST", path("s", space, "disputes", claim), body);
export const tell = (space, body) => send("POST", path("s", space, "tell"), body);
export const fragmentation = (space) => send("GET", path("s", space, "defrag"));
export const defrag = (space) => send("POST", path("s", space, "defrag"), {});
export const recent = async (space, since, limit = "") => (await send("GET", path("s", space, "recent") + query({ since, limit }))).changes;
export const changes = async (space) => (await send("GET", path("s", space, "changes"))).changes;
export const change = (space, id) => send("GET", path("s", space, "changes", id));
export const decide = (space, id, action, body) => send("POST", path("s", space, "changes", id, action), body);
