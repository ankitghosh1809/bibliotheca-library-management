// Staff accounts and the activity log (admins only).

import { get, patch, post, session } from "../api.js";
import {
  add, button, confirmDialog, field, fill, form, h, input, pageHead, section, select, showPassword, submit, table, tag,
  when,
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

export async function activity(root) {
  const { entries } = await get("/api/audit");
  add(root, pageHead("Activity"), h("p", { class: "hint spaced" }, "The latest 200 changes, newest first."),
    table(["When", "Who", "Action", "Detail"],
      entries.map((e) => [when(e.at), e.by, e.action, e.detail]), "Nothing yet."));
}
