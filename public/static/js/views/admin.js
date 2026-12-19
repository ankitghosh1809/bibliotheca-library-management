// Staff accounts and the activity log (admins only).

import { del, get, patch, post, session } from "../api.js";
import {
  add, button, confirmDialog, dayWithWeekday, field, fill, form, h, input, pageHead, plural, section, select,
  showPassword, submit, table, tag, toast, when,
} from "../dom.js";

export async function staff(root) {
  const results = h("div");

  async function load() {
    const data = await get("/api/staff");
    fill(results, table(["Username", "Name", "Email", "Role", "Status", ""], data.staff.map((account) => {
      const own = account.id === session.user.id;
      const toggle = () => confirmDialog(account.active ? "Disable account" : "Enable account",
        `${account.name} (${account.member_id})`, account.active ? "Disable" : "Enable", async () => {
          await patch(`/api/staff/${account.id}`, { active: !account.active });
          await load();
        });
      const reset = () => confirmDialog("Reset password", `${account.name} will be signed out.`, "Reset", async () => {
        const result = await post(`/api/staff/${account.id}/password`);
        showPassword(account.name, result.temporary_password);
      });
      return [h("span", { class: "mono" }, account.member_id), account.name, account.email ?? "—", account.role,
        tag(account.active ? "active" : "disabled"),
        own ? "You" : h("div", { class: "btn-row" },
          button(account.active ? "Disable" : "Enable", toggle), button("Reset password", reset))];
    }), "No staff accounts."));
  }

  const username = input({ required: true, maxLength: 32 });
  const name = input({ required: true, maxLength: 120 });
  const email = input({ type: "email", maxLength: 254 });
  const role = select([["librarian", "Librarian"], ["admin", "Admin"]]);
  const addForm = form({ class: "form-card wide" }, async (element) => {
    const result = await post("/api/staff",
      { username: username.value, name: name.value, email: email.value, role: role.value });
    element.reset();
    showPassword(result.member.name, result.temporary_password);
    await load();
  },
  h("h2", { class: "form-subtitle" }, "Add a staff account"),
  h("div", { class: "form-grid" }, field("Username", username), field("Name", name), field("Email", email, "optional"),
    field("Role", role)),
  h("p", { class: "hint spaced" }, "Librarians run the desk. Admins can also manage staff, waive charges and see activity."),
  submit("Add account"));

  add(root, pageHead("Staff"), addForm, section("Accounts", results));
  await load();
}

export async function closedDays(root) {
  const admin = session.user.role === "admin";
  const results = h("div");

  function show({ weekly, days }) {
    const reopen = (entry) => confirmDialog("Reopen this day?",
      `${dayWithWeekday(entry.day)} (${entry.reason}) counts as an ordinary open day again. Due dates that had moved `
      + "because of it go back to where they were.", "Reopen", async () => {
        show(await del(`/api/closed-days/${entry.id}`));
      });
    fill(results,
      h("p", { class: "hint spaced" }, weekly.length
        ? `Every ${weekly.join(" and ")} the library is closed. That is set by the server, not here.`
        : "There is no weekly day off."),
      table(["Date", "Reason", ...(admin ? [""] : [])],
        days.map((entry) => [dayWithWeekday(entry.day), entry.reason,
          ...(admin ? [button("Reopen", () => reopen(entry))] : [])]),
        "No holidays are listed. The last 30 days and everything coming up appear here."));
  }

  const first = input({ type: "date", required: true });
  const last = input({ type: "date" });
  const reason = input({ required: true, maxLength: 100, placeholder: "e.g. Diwali" });
  const addForm = form({ class: "form-card wide" }, async (element) => {
    const result = await post("/api/closed-days", { from: first.value, to: last.value || undefined, reason: reason.value });
    element.reset();
    toast(result.already_closed
      ? `${plural(result.added, "day")} closed. ${result.already_closed} were closed already.`
      : `${plural(result.added, "day")} closed.`);
    show(result);
  },
  h("h2", { class: "form-subtitle" }, "Close the library for a holiday"),
  h("div", { class: "form-grid" }, field("First day", first), field("Last day", last, "optional, for several days"),
    field("Reason", reason)),
  h("p", { class: "hint spaced" }, "Nothing falls due on a closed day and no fine builds up. A book due on one is due "
    + "the next open day. Members and staff see this in their due dates straight away."),
  submit("Close these days"));

  add(root, pageHead("Closed days"), admin ? addForm : null, section("Holidays", results));
  show(await get("/api/closed-days"));
}

export async function activity(root) {
  const { entries } = await get("/api/audit");
  add(root, pageHead("Activity"), h("p", { class: "hint spaced" }, "The latest 200 changes, newest first."),
    table(["When", "Who", "Action", "Detail"],
      entries.map((e) => [when(e.at), e.by, e.action, e.detail]), "Nothing yet."));
}
