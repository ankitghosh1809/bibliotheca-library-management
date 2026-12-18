import { get, patch, post } from "../api.js";
import {
  add, button, confirmDialog, csvPicker, downloadCsv, field, fill, form, formDialog, h, input, latestOnly,
  money, notice, pageHead, pager, plural, searchBox, section, showPassword, skippedRows, submit, table, tag, toast,
} from "../dom.js";
import { accountPanels } from "./account.js";

async function memberPage(root, id) {
  const body = h("div");
  add(root, body);

  async function load() {
    const account = await get(`/api/members/${encodeURIComponent(id)}`);
    const { member } = account;

    const edit = () => {
      const name = input({ required: true, maxLength: 120, value: member.name });
      const email = input({ type: "email", maxLength: 254, value: member.email ?? "" });
      formDialog("Edit member", [field("Name", name), field("Email", email, "for reminders")], "Save", async () => {
        await patch(`/api/members/${member.id}`, { name: name.value, email: email.value });
        toast("Saved.");
        await load();
      });
    };
    const reset = () => confirmDialog("Reset password",
      `${member.name} will be signed out and get a new temporary password.`, "Reset", async () => {
        const result = await post(`/api/members/${member.id}/password`);
        showPassword(member.name, result.temporary_password);
      });
    const toggle = () => confirmDialog(member.active ? "Disable account" : "Enable account",
      member.active ? `${member.name} will not be able to sign in or borrow. Their history is kept.`
        : `${member.name} will be able to sign in and borrow again.`,
      member.active ? "Disable" : "Enable", async () => {
        await patch(`/api/members/${member.id}`, { active: !member.active });
        await load();
      });

    fill(body,
      pageHead(member.name, tag(member.active ? "active" : "disabled"), button("Edit", edit),
        button("Reset password", reset), button(member.active ? "Disable" : "Enable", toggle)),
      h("p", { class: "member-line" }, h("span", { class: "mono" }, member.member_id),
        member.email ? ` · ${member.email}` : " · no email", " · ", h("a", { href: "#/members" }, "All members")),
      accountPanels(account, load));
  }
  await load();
}

export async function members(root, { id }) {
  if (id) return memberPage(root, id);
  const results = h("div");
  let page = 1;

  const load = latestOnly(
    () => get(`/api/members?${new URLSearchParams({ q: search.box.value.trim(), page })}`),
    (data) => fill(results,
      table(["ID", "Name", "Email", "On loan", "Unpaid", "Status", ""], data.members.map((m) => [
        h("span", { class: "mono" }, m.member_id), m.name, m.email ?? "—", m.on_loan,
        m.unpaid ? money(m.unpaid) : "—", tag(m.active ? "active" : "disabled"),
        h("a", { class: "btn btn-outline btn-sm", href: `#/members/${m.id}` }, "Open"),
      ]), "No members found."),
      pager(data, (to) => { page = to; return load(); })),
  );
  const search = searchBox("Search name, ID or email…", () => { page = 1; return load(); });

  const code = input({ required: true, maxLength: 32, placeholder: "e.g. STU2026001" });
  const name = input({ required: true, maxLength: 120 });
  const email = input({ type: "email", maxLength: 254 });
  const addForm = form({ class: "form-card wide" }, async (element) => {
    const result = await post("/api/members", { member_id: code.value, name: name.value, email: email.value });
    element.reset();
    showPassword(`${result.member.name} (${result.member.member_id})`, result.temporary_password);
    await load();
  },
  h("h2", { class: "form-subtitle" }, "Add a member"),
  h("div", { class: "form-grid" }, field("Member ID / roll number", code), field("Name", name),
    field("Email", email, "optional")),
  submit("Add member"));

  const importer = csvPicker("Import CSV", async (csv) => {
    const { created, skipped } = await post("/api/members/import", { csv });
    await load();
    const download = () => downloadCsv("new-members.csv", [["member_id", "name", "temporary_password"],
      ...created.map((c) => [c.member_id, c.name, c.temporary_password])]);
    notice(`${plural(created.length, "member")} added`,
      created.length ? [h("p", {}, "Download the temporary passwords now. They can't be shown again."),
        button("Download passwords", download)] : null,
      skippedRows(skipped));
  });

  add(root, pageHead("Members", importer),
    h("p", { class: "hint spaced" }, "CSV columns: member_id, name, email (optional). Up to 200 rows at a time."),
    addForm,
    section("All members", h("div", { class: "toolbar" }, search.element), results));
  await load();
}
