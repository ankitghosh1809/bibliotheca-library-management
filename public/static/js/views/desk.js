// The circulation desk. A USB barcode scanner types the code and presses Enter.

import { get, post, session } from "../api.js";
import {
  CHARGE_KINDS, add, attempt, button, day, field, fill, form, h, input, money, pageHead, plural, submit, toast,
} from "../dom.js";

/** A box that is scanned into: selecting its text means the next scan replaces it. */
function scanInput(value = "") {
  const box = input({ required: true, maxLength: 32, placeholder: "Scan or type", value });
  box.addEventListener("click", () => box.select());
  return box;
}

function reselect(box) {
  box.focus();
  box.select();
}

function memberSummary({ member, blocks, loans, holds }) {
  return [
    h("p", { class: "who-name" }, h("a", { href: `#/members/${member.id}` }, member.name),
      h("span", { class: "sub" }, `${loans.length} of ${session.policy.max_loans} books on loan`)),
    blocks.length ? h("p", { class: "notice warn" }, blocks.join(" ")) : h("p", { class: "notice good" }, "Clear to borrow."),
    holds.filter((hold) => hold.status === "ready").map((hold) =>
      h("p", { class: "notice info" }, `Reserved and waiting: “${hold.title}”, copy ${hold.barcode}.`)),
    loans.map((loan) => h("p", { class: "who-loan" }, `${loan.title} (${loan.barcode}) · due ${day(loan.due_on)}`)),
  ];
}

function issueCard() {
  const code = scanInput();
  const barcode = scanInput();
  const who = h("div");
  let shown = "";
  let pending = Promise.resolve(true);

  async function showMember() {
    const wanted = code.value.trim();
    shown = wanted;
    if (!wanted) {
      fill(who);
      return true;
    }
    try {
      const data = await get(`/api/desk/member/${encodeURIComponent(wanted)}`);
      if (shown === wanted) fill(who, memberSummary(data));
      return true;
    } catch (error) {
      if (shown === wanted) fill(who, h("p", { class: "notice warn" }, error.message));
      return false;
    }
  }
  function lookUp() {
    if (code.value.trim() !== shown) pending = showMember();
    return pending;
  }
  code.addEventListener("change", lookUp);
  code.addEventListener("keydown", async (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault(); // scanning a card must not submit the whole form
    const found = lookUp();
    barcode.focus(); // at once, so a quick second scan lands in the right box
    if (!(await found) && !barcode.value) reselect(code);
  });

  const element = form({ class: "form-card stack" }, async () => {
    const copy = barcode.value.trim();
    barcode.value = "";
    try {
      const { loan } = await post("/api/issue", { member_id: code.value, barcode: copy });
      toast(`“${loan.title}” issued to ${loan.member.name}. Due ${day(loan.due_on)}.`);
    } catch (error) {
      barcode.value ||= copy;
      throw error;
    } finally {
      await showMember();
      reselect(barcode);
    }
  },
  h("h2", { class: "form-subtitle" }, "Issue a book"),
  field("Member ID", code), who, field("Copy barcode", barcode), submit("Issue book"));

  return { element, focus: () => code.focus() };
}

function returnCard(prefill) {
  const barcode = scanInput(prefill ?? "");
  const result = h("div", { class: "stack" });

  function outcome({ loan, charges, total, held_for: held }) {
    const breakdown = charges.map((c) => `${CHARGE_KINDS[c.kind].toLowerCase()} ${money(c.amount)}`).join(", ");
    const undo = button("Undo this return", async () => {
      await post(`/api/loans/${loan.id}/undo-return`);
      fill(result, h("p", { class: "notice info" },
        `Return undone. “${loan.title}” is on loan to ${loan.member.name} again.`));
      toast("Return undone.");
    });
    return [
      h("p", { class: "notice good" }, `“${loan.title}” returned by ${loan.member.name}.`),
      total ? h("p", { class: "notice warn" }, `Charged ${money(total)} (${breakdown}). `,
        h("a", { href: `#/members/${loan.member.id}` }, "Collect payment")) : null,
      held ? h("p", { class: "notice info" }, h("strong", {}, "Set this copy aside "),
        `for ${held.member.name} (${held.member.member_id}) until ${day(held.ready_until)}.`) : null,
      h("p", { class: "hint" }, "Scanned the wrong book? ", undo),
    ];
  }

  function confirmForm({ loan, quote }) {
    const choices = [["good", "Good"], ["damaged", "Damaged"], ["lost", "Lost"]].map(([value, text]) =>
      h("label", { class: "cond-opt" },
        h("input", { type: "radio", name: "condition", value, checked: value === "good" }),
        h("span", { class: `cond-badge ${value}` }, `${text} · ${money(quote[value].total)}`)));
    return form({ class: "stack" }, async (element) => {
      const condition = element.querySelector("input[name=condition]:checked").value;
      const done = await post(`/api/loans/${loan.id}/return`, { condition });
      fill(result, outcome(done));
      barcode.value = "";
      barcode.focus();
    },
    h("div", {},
      h("p", { class: "who-name" }, loan.title),
      h("p", {}, `${loan.member.name} (${loan.member.member_id}) · due ${day(loan.due_on)}`,
        loan.overdue_days ? h("span", { class: "late" }, ` · ${plural(loan.overdue_days, "day")} late`) : null)),
    h("div", { class: "condition-group", role: "radiogroup", "aria-label": "Condition of the book" }, choices),
    submit("Confirm return"));
  }

  async function find() {
    fill(result);
    reselect(barcode); // whatever happens next, the next scan replaces this code
    const wanted = barcode.value.trim();
    const data = await get(`/api/loans/lookup?barcode=${encodeURIComponent(wanted)}`);
    if (barcode.value.trim() === wanted) fill(result, confirmForm(data));
  }

  const element = h("div", { class: "form-card stack" },
    h("h2", { class: "form-subtitle" }, "Return a book"),
    form({ class: "scan-row" }, find, field("Copy barcode", barcode),
      h("button", { type: "submit", class: "btn btn-outline" }, "Find loan")),
    result);
  if (prefill) attempt(find);
  return element;
}

export function desk(root, { params }) {
  const { policy } = session;
  const issue = issueCard();
  const prefill = params.get("barcode");
  add(root, pageHead("Circulation desk",
    h("span", { class: "info-chip" }, `${policy.loan_days}-day loans`),
    h("span", { class: "info-chip" }, `${money(policy.fine_per_day)} a day late fine`),
    h("span", { class: "info-chip" }, `Up to ${policy.max_loans} books`),
    policy.closed_weekdays.length
      ? h("span", { class: "info-chip" }, `Closed ${policy.closed_weekdays.map((name) => name.slice(0, 3)).join(", ")}`)
      : null),
  h("div", { class: "two-col" }, issue.element, returnCard(prefill)));
  if (!prefill) issue.focus();
}
