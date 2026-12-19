// Small helpers for building the page. Text is always inserted as text, never parsed as HTML.

export function h(tagName, props, ...children) {
  const element = document.createElement(tagName);
  for (const [name, value] of Object.entries(props ?? {})) {
    if (value === undefined || value === null || value === false) continue;
    if (name === "class") element.className = value;
    else if (name.startsWith("on")) element.addEventListener(name.slice(2).toLowerCase(), value);
    else if (name in element && name !== "list" && name !== "form") element[name] = value;
    else element.setAttribute(name, value === true ? "" : value);
  }
  return add(element, ...children);
}

export function add(element, ...children) {
  element.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return element;
}

export function fill(element, ...children) {
  element.replaceChildren();
  return add(element, ...children);
}

export function go(hash) {
  if (location.hash === hash) window.dispatchEvent(new HashChangeEvent("hashchange"));
  else location.hash = hash;
}

// ── Formatting ──────────────────────────────────────────────

const wholeRupees = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 });
const withPaise = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", minimumFractionDigits: 2 });
export const money = (value) => (Number.isInteger(value) ? wholeRupees : withPaise).format(value);

export function day(value) {
  if (!value) return "—";
  const [year, month, date] = value.split("-").map(Number);
  return new Date(year, month - 1, date).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
}

/** "2026-12-25" as "Fri, 25 Dec 2026". */
export function dayWithWeekday(value) {
  const [year, month, date] = value.split("-").map(Number);
  return new Date(year, month - 1, date).toLocaleDateString("en-IN",
    { weekday: "short", day: "numeric", month: "short", year: "numeric" });
}

/** A date as a form field wants it, "2026-12-25", today plus `plusDays` on this computer's clock. */
export function isoDate(plusDays = 0) {
  const date = new Date();
  date.setDate(date.getDate() + plusDays);
  return [date.getFullYear(), String(date.getMonth() + 1).padStart(2, "0"), String(date.getDate()).padStart(2, "0")]
    .join("-");
}

/** "2026-12-17 17:52", already in the library's time, as "17 Dec 2026, 17:52". */
export function when(value) {
  const [date, time] = value.split(" ");
  return `${day(date)}, ${time}`;
}

export const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

const LABELS = {
  available: "Available", on_loan: "On loan", held: "Reserved", damaged: "Damaged", lost: "Lost",
  withdrawn: "Withdrawn", good: "Returned", unpaid: "Unpaid", paid: "Paid", waived: "Waived",
  overdue: "Overdue", ready: "Ready", waiting: "Waiting", active: "Active", disabled: "Disabled",
  void: "Cancelled", voided: "Voided",
};
export const label = (key) => LABELS[key] ?? key;
export const tag = (key) => h("span", { class: `tag tag-${key}` }, label(key));
export const CHARGE_KINDS = { overdue: "Late return", damage: "Damage", lost: "Lost book" };

// ── Messages and actions ────────────────────────────────────

let hideTimer;
export function toast(message, kind = "success") {
  const box = document.getElementById("toast");
  box.textContent = message;
  box.className = `toast ${kind}`;
  clearTimeout(hideTimer);
  hideTimer = setTimeout(() => box.classList.add("hidden"), kind === "error" ? 7000 : 4000);
}

/** Run an action, keeping its button disabled meanwhile and showing any error. */
export async function attempt(task, control) {
  if (control) control.disabled = true;
  try {
    await task();
  } catch (error) {
    toast(error.message, "error");
  } finally {
    if (control) control.disabled = false;
  }
}

export function button(text, onClick, style = "btn btn-outline btn-sm") {
  return h("button", { type: "button", class: style, onClick: (e) => attempt(onClick, e.currentTarget) }, text);
}

// ── Forms ───────────────────────────────────────────────────

export const input = (props) => h("input", { type: "text", autocomplete: "off", ...props });

export function select(options, { value, ...props } = {}) {
  const element = h("select", props, options.map(([v, text]) => h("option", { value: v }, text)));
  if (value !== undefined) element.value = value;
  return element;
}

export function field(text, control, note) {
  return h("label", { class: "field" },
    h("span", { class: "field-label" }, text, note ? h("span", { class: "note" }, ` ${note}`) : null),
    control);
}

export const submit = (text) => h("button", { type: "submit", class: "btn btn-primary" }, text);

export function form(props, onSubmit, ...children) {
  const element = h("form", props, ...children);
  element.addEventListener("submit", (event) => {
    event.preventDefault();
    attempt(() => onSubmit(element), element.querySelector("button[type=submit]"));
  });
  return element;
}

// ── Layout ──────────────────────────────────────────────────

export const pageHead = (title, ...actions) => h("div", { class: "panel-head" },
  h("h1", { class: "panel-title" }, title),
  h("div", { class: "panel-actions" }, actions));

export const section = (title, ...content) => [h("h2", { class: "section-sub" }, title), content];

export function table(headings, rows, empty) {
  if (!rows.length) return h("div", { class: "table-wrap" }, h("p", { class: "empty-msg" }, empty));
  // On phones each row becomes a card, and `data-label` names each value.
  const cell = (content, column) => (content === null || content === ""
    ? h("td", { class: "blank" })
    : h("td", { "data-label": headings[column] }, h("div", {}, content)));
  return h("div", { class: "table-wrap" },
    h("table", { class: "data-table" },
      h("thead", {}, h("tr", {}, headings.map((text) => h("th", {}, text)))),
      h("tbody", {}, rows.map((cells) => h("tr", {}, cells.map(cell))))));
}

export function pager({ page, per_page: size, total }, show) {
  const last = Math.max(1, Math.ceil(total / size));
  if (last === 1 && page === 1) return null;
  const move = (to, text) => h("button", {
    type: "button", class: "btn btn-outline btn-sm", disabled: to < 1 || to > last,
    onClick: () => attempt(() => show(to)),
  }, text);
  return h("div", { class: "pager" }, move(page - 1, "← Previous"), h("span", {}, `Page ${page} of ${last}`),
    move(page + 1, "Next →"));
}

/** A search box that calls `run` shortly after typing stops. */
export function searchBox(placeholder, run) {
  let wait;
  const box = input({ type: "search", placeholder, maxLength: 100, "aria-label": placeholder });
  box.addEventListener("input", () => {
    clearTimeout(wait);
    wait = setTimeout(() => attempt(run), 250);
  });
  return { box, element: h("div", { class: "search-box" }, box) };
}

/** Wrap a loader so a slow, older response can't overwrite a newer one. */
export function latestOnly(fetcher, show) {
  let newest = 0;
  return async () => {
    const ticket = ++newest;
    const data = await fetcher();
    if (ticket === newest) show(data);
  };
}

// ── Dialogs ─────────────────────────────────────────────────

export function openDialog(title, ...content) {
  const body = h("div", { class: "dialog-body" }, h("h2", { class: "form-subtitle" }, title), content);
  const box = h("dialog", { class: "dialog", "aria-label": title }, body);
  box.addEventListener("close", () => box.remove());
  document.body.append(box);
  box.showModal();
  return box;
}

export function notice(title, ...content) {
  const box = openDialog(title, content, h("div", { class: "dialog-actions" },
    h("button", { type: "button", class: "btn btn-primary", onClick: () => box.close() }, "Done")));
  return box;
}

/** A dialog with a form. It stays open and shows the problem if `onSubmit` fails. */
export function formDialog(title, content, okLabel, onSubmit, okStyle = "btn btn-primary") {
  const box = openDialog(title);
  const problem = h("p", { class: "notice warn hidden", role: "alert" });
  const ok = h("button", { type: "submit", class: okStyle }, okLabel);
  const element = h("form", {}, content, problem, h("div", { class: "dialog-actions" },
    h("button", { type: "button", class: "btn btn-outline", onClick: () => box.close() }, "Cancel"), ok));
  element.addEventListener("submit", async (event) => {
    event.preventDefault();
    ok.disabled = true;
    problem.classList.add("hidden");
    try {
      await onSubmit();
      box.close();
    } catch (error) {
      problem.textContent = error.message;
      problem.classList.remove("hidden");
    } finally {
      ok.disabled = false;
    }
  });
  box.firstElementChild.append(element);
  element.querySelector("input, select, textarea")?.focus();
  return box;
}

export const confirmDialog = (title, message, okLabel, action) =>
  formDialog(title, h("p", {}, message), okLabel, action);

export function showPassword(who, password) {
  const copy = h("button", { type: "button", class: "btn btn-outline btn-sm" }, "Copy");
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(password);
      copy.textContent = "Copied";
    } catch {
      copy.textContent = "Select the password above to copy it";
    }
  });
  notice("Temporary password",
    h("p", {}, `Give this to ${who}. It is shown only once, and must be changed at first sign-in.`),
    h("p", { class: "secret" }, password),
    copy);
}

// ── CSV ─────────────────────────────────────────────────────

export function downloadCsv(filename, rows) {
  const cell = (value) => {
    let text = String(value ?? "");
    if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`; // stop spreadsheets running it as a formula
    return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
  };
  const csv = "\ufeff" + rows.map((row) => row.map(cell).join(",")).join("\r\n");
  const link = h("a", { href: URL.createObjectURL(new Blob([csv], { type: "text/csv" })), download: filename });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

export function csvPicker(text, onText) {
  const picker = h("input", { type: "file", accept: ".csv,text/csv", class: "hidden" });
  const trigger = h("button", { type: "button", class: "btn btn-outline", onClick: () => picker.click() }, text);
  picker.addEventListener("change", () => attempt(async () => {
    const [file] = picker.files;
    if (!file) return;
    try {
      await onText(await file.text());
    } finally {
      picker.value = ""; // so the same file can be chosen again
    }
  }, trigger));
  return [trigger, picker];
}

export const skippedRows = (skipped) => (skipped.length ? [
  h("p", {}, `${plural(skipped.length, "row")} skipped:`),
  h("ul", { class: "skipped" }, skipped.slice(0, 50).map((s) => h("li", {}, `Line ${s.line}: ${s.reason}`))),
] : null);
