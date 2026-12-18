import { get } from "../api.js";
import { add, attempt, day, fill, h, latestOnly, money, pageHead, pager, table, tag } from "../dom.js";

const FILTERS = [["all", "All"], ["open", "On loan"], ["overdue", "Overdue"], ["returned", "Returned"],
  ["damaged", "Damaged"], ["lost", "Lost"]];

export async function loans(root) {
  const results = h("div");
  let status = "all";
  let page = 1;

  const load = latestOnly(
    () => get(`/api/loans?${new URLSearchParams({ status, page })}`),
    (data) => fill(results,
      table(["Txn", "Book", "Member", "Issued", "Due", "Returned", "Status", "Fine so far"], data.loans.map((loan) => [
        h("span", { class: "mono" }, loan.txn_id),
        [loan.title, h("span", { class: "sub mono" }, loan.barcode)],
        [h("a", { href: `#/members/${loan.member.id}` }, loan.member.name),
          h("span", { class: "sub mono" }, loan.member.member_id)],
        day(loan.issued_on),
        day(loan.due_on),
        day(loan.returned_on),
        tag(loan.returned_on ? loan.outcome : loan.overdue_days ? "overdue" : "on_loan"),
        loan.fine_so_far ? money(loan.fine_so_far) : "—",
      ]), "No loans to show."),
      pager(data, (to) => { page = to; return load(); })),
  );

  const tabs = FILTERS.map(([value, text]) => {
    const tab = h("button", { type: "button", class: value === status ? "ftab active" : "ftab" }, text);
    tab.addEventListener("click", () => attempt(() => {
      status = value;
      page = 1;
      tabs.forEach((other) => other.classList.toggle("active", other === tab));
      return load();
    }));
    return tab;
  });

  add(root, pageHead("Loans", h("div", { class: "filter-tabs" }, tabs),
    h("a", { class: "btn btn-outline btn-sm", href: "/api/export/loans.csv", download: "" }, "Download CSV")), results);
  await load();
}
