// A member's loans, reservations, charges and receipts. Used by members and by staff.

import { del, get, patch, post, session } from "../api.js";
import {
  CHARGE_KINDS, add, button, confirmDialog, day, field, fill, form, formDialog, h, input, isoDate, money, notice,
  pageHead, plural, section, select, submit, table, tag, toast, when,
} from "../dom.js";

export async function myBooks(root) {
  const body = h("div");
  add(root, pageHead("My books"), body);
  const load = async () => fill(body, accountPanels(await get("/api/me"), load));
  await load();
}

function receipt(payment, member) {
  const rows = [
    ["Receipt", payment.receipt_no], ["Date", when(payment.at)], ["Member", `${member.name} (${member.member_id})`],
    ["Amount", money(payment.amount)], ["Paid by", payment.method.toUpperCase()],
    ["Reference", payment.reference ?? "—"],
    payment.voided ? ["VOID", `${when(payment.voided_at)} · ${payment.void_reason}`] : null,
  ].filter(Boolean);
  notice(payment.voided ? "Bibliotheca — payment receipt (VOID)" : "Bibliotheca — payment receipt",
    h("dl", { class: "details" }, rows.map(([term, text]) => [h("dt", {}, term), h("dd", {}, text)])),
    h("button", { type: "button", class: "btn btn-outline btn-sm", onClick: () => window.print() }, "Print"));
}

function voidDialog(payment, member, reload) {
  const reason = input({ required: true, maxLength: 150, placeholder: "e.g. entered for the wrong member" });
  formDialog(`Void receipt ${payment.receipt_no}`, [
    h("p", {}, `${money(payment.amount)} from ${member.name} will stop counting as collected, and the charges it `
      + "covered will be owed again. The receipt stays on record, marked void."),
    field("Reason", reason),
  ], "Void receipt", async () => {
    await post(`/api/payments/${payment.id}/void`, { reason: reason.value });
    toast("Receipt voided.");
    await reload();
  }, "btn btn-danger");
}

function dueDateDialog(loan, reload) {
  const admin = session.user.role === "admin";
  const due = input({ type: "date", required: true, value: loan.due_on, max: isoDate(365),
    min: admin ? loan.issued_on : isoDate() });
  const reason = input({ required: true, maxLength: 120, placeholder: "e.g. member is unwell" });
  formDialog(`Change due date: ${loan.title}`, [field("New due date", due), field("Reason", reason)], "Save", async () => {
    const result = await patch(`/api/loans/${loan.id}/due`, { due_on: due.value, reason: reason.value });
    toast(result.moved_to_open_day
      ? `The library is closed that day, so the book is now due ${day(result.loan.due_on)}.`
      : `Now due ${day(result.loan.due_on)}.`);
    await reload();
  });
}

function undoReturnDialog(loan, member, reload) {
  confirmDialog("Undo this return?",
    `“${loan.title}” goes back on loan to ${member.name}. Any charges raised when it came back are cancelled.`,
    "Undo return", async () => {
      await post(`/api/loans/${loan.id}/undo-return`);
      toast("Return undone. The book is on loan again.");
      await reload();
    });
}

function waiveDialog(charge, reload) {
  const reason = input({ required: true, maxLength: 200 });
  formDialog(`Waive ${money(charge.amount)}`, field("Reason", reason), "Waive charge", async () => {
    await post(`/api/charges/${charge.id}/waive`, { reason: reason.value });
    toast("Charge waived.");
    await reload();
  });
}

function charges(account, reload) {
  const { member } = account;
  const role = session.user.role;
  const staff = role !== "member";
  const picked = new Map(); // unpaid charge id -> its checkbox and amount
  // the tick boxes and Waive buttons only appear while there is something to collect
  const collecting = staff && account.charges.some((charge) => charge.status === "unpaid");

  const rows = account.charges.map((charge) => {
    const state = [tag(charge.status),
      charge.receipt_no ? h("span", { class: "sub mono" }, charge.receipt_no) : null,
      charge.waive_reason ? h("span", { class: "sub" }, charge.waive_reason) : null];
    const row = [day(charge.created_on), charge.title, CHARGE_KINDS[charge.kind], money(charge.amount), state];
    if (!collecting) return row;
    let choose = "";
    let waive = "";
    if (charge.status === "unpaid") {
      choose = h("input", { type: "checkbox", checked: true, "aria-label": `Include ${charge.title}` });
      picked.set(charge.id, { box: choose, amount: charge.amount });
      if (role === "admin") waive = button("Waive", () => waiveDialog(charge, reload));
    }
    return [choose, ...row, waive];
  });
  const headings = ["Date", "Book", "For", "Amount", "Status"];
  const list = table(collecting ? ["Pay", ...headings, ""] : headings, rows, "No charges.");

  let payment = null;
  if (staff && picked.size) {
    const method = select([["cash", "Cash"], ["upi", "UPI"], ["card", "Card"], ["other", "Other"]]);
    const reference = input({ maxLength: 80, placeholder: "UPI or card reference (optional)" });
    const pay = submit("");
    const chosen = () => [...picked].filter(([, p]) => p.box.checked);
    const update = () => {
      const total = chosen().reduce((sum, [, p]) => sum + Math.round(p.amount * 100), 0) / 100;
      pay.textContent = `Record payment of ${money(total)}`;
      pay.disabled = !total;
    };
    picked.forEach((p) => p.box.addEventListener("change", update));
    update();
    payment = form({ class: "pay-row" }, async () => {
      const result = await post(`/api/members/${member.id}/payments`,
        { charge_ids: chosen().map(([id]) => id), method: method.value, reference: reference.value });
      await reload();
      receipt(result.payment, member);
    }, field("Paid by", method), field("Reference", reference), pay);
  }

  const owed = account.unpaid ? ` · ${money(account.unpaid)} unpaid` : "";
  return section(`Charges${owed}`, list, payment);
}

export function accountPanels(account, reload) {
  const staff = session.user.role !== "member";
  const { member, blocks } = account;

  const loans = account.loans.map((loan) => [
    loan.title,
    h("span", { class: "mono" }, loan.barcode),
    day(loan.issued_on),
    loan.overdue_days
      ? h("span", { class: "late" }, `${day(loan.due_on)} · ${plural(loan.overdue_days, "day")} late`)
      : day(loan.due_on),
    loan.fine_so_far ? money(loan.fine_so_far) : "—",
    h("div", { class: "btn-row" },
      button("Renew", async () => {
        const result = await post(`/api/loans/${loan.id}/renew`);
        toast(`Renewed. Now due ${day(result.loan.due_on)}.`);
        await reload();
      }),
      staff ? h("a", { class: "btn btn-outline btn-sm", href: `#/desk?barcode=${encodeURIComponent(loan.barcode)}` },
        "Return") : null,
      staff ? button("Change due date", () => dueDateDialog(loan, reload)) : null),
  ]);

  const holds = account.holds.map((hold) => [
    hold.title,
    hold.status === "ready"
      ? [tag("ready"), ` Collect copy ${hold.barcode} by ${day(hold.ready_until)}`]
      : tag("waiting"),
    button("Cancel", async () => {
      await del(`/api/holds/${hold.id}`);
      toast("Reservation cancelled.");
      await reload();
    }),
  ]);

  return [
    blocks.length ? h("p", { class: "notice warn" }, h("strong", {}, "Borrowing is paused. "), blocks.join(" ")) : null,
    section("On loan", table(["Book", "Copy", "Issued", "Due", "Fine so far", ""], loans, "Nothing on loan.")),
    section("Reservations", table(["Book", "Status", ""], holds, "No reservations.")),
    charges(account, reload),
    section("Receipts", table(["Receipt", "Date", "Amount", "Paid by", ""], account.payments.map((p) => [
      [h("span", { class: "mono" }, p.receipt_no), p.voided ? tag("voided") : null],
      when(p.at), p.voided ? h("s", {}, money(p.amount)) : money(p.amount), p.method.toUpperCase(),
      h("div", { class: "btn-row" }, button("View", () => receipt(p, member)),
        session.user.role === "admin" && !p.voided ? button("Void", () => voidDialog(p, member, reload)) : null),
    ]), "No payments yet.")),
    section("Past loans", table(["Book", "Copy", "Issued", "Returned", "Condition", ...(staff ? [""] : [])],
      account.history.map((loan) => [
        loan.title, h("span", { class: "mono" }, loan.barcode), day(loan.issued_on), day(loan.returned_on),
        tag(loan.outcome),
        ...(staff ? [loan.can_undo ? button("Undo return", () => undoReturnDialog(loan, member, reload)) : ""] : []),
      ]), "Nothing returned yet.")),
  ];
}
