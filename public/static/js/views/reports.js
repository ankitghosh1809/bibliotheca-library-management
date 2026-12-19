import { get, post, session } from "../api.js";
import { add, button, day, fill, h, money, notice, pageHead, plural, section, table } from "../dom.js";

const card = (title, value, note, highlight) => h("div", { class: highlight ? "report-card highlight" : "report-card" },
  h("div", { class: "rc-label" }, title),
  h("div", { class: "rc-value" }, value),
  note ? h("div", { class: "rc-sub" }, note) : null);

async function sendReminders() {
  const result = await post("/api/reminders");
  notice("Reminders",
    h("p", {}, `${result.sent} sent, ${result.failed} failed.`),
    result.pending ? h("p", {}, `${plural(result.pending, "reminder")} waiting to be sent.`) : null,
    result.expired_holds ? h("p", {}, `${plural(result.expired_holds, "uncollected reservation")} passed on.`) : null,
    result.note ? h("p", { class: "hint" }, result.note) : null);
}

export async function reports(root) {
  const body = h("div");

  async function load() {
    const { stock, members, money: totals, overdue, popular } = await get("/api/report");
    fill(body,
      h("div", { class: "report-grid" },
        card("Titles", stock.titles, plural(stock.copies, "copy", "copies")),
        card("On the shelf", stock.available, `${stock.on_loan} on loan · ${stock.held} reserved`),
        card("Damaged / lost", `${stock.damaged} / ${stock.lost}`, "copies"),
        card("Members", members, "active")),
      h("div", { class: "report-grid" },
        card("Collected", money(totals.collected),
          totals.voided ? `payments received · ${money(totals.voided)} voided` : "payments received", true),
        card("Outstanding", money(totals.outstanding), "charged, not yet paid"),
        card("Accruing", money(totals.accruing), "on books still overdue"),
        card("Charged", money(totals.charged), `${money(totals.waived)} waived`)),
      section("Overdue books", table(["Book", "Member", "Due", "Days late", "Fine so far", ""], overdue.map((loan) => [
        [loan.title, h("span", { class: "sub mono" }, loan.barcode)],
        h("a", { href: `#/members/${loan.member.id}` }, loan.member.name),
        day(loan.due_on), loan.overdue_days, money(loan.fine_so_far),
        h("a", { class: "btn btn-outline btn-sm", href: `#/desk?barcode=${encodeURIComponent(loan.barcode)}` }, "Return"),
      ]), "No overdue books. All clear! ✓")),
      section("Most borrowed", table(["Title", "Author", "Loans"],
        popular.map((b) => [b.title, b.author, b.loans]), "Nothing has been borrowed yet.")),
      section("Downloads", h("div", { class: "btn-row" }, ["loans", "books", "members", "charges"].map((kind) =>
        h("a", { class: "btn btn-outline", href: `/api/export/${kind}.csv`, download: "" }, `${kind}.csv`)))));
  }

  add(root, pageHead("Reports",
    button("↻ Refresh", load),
    session.user.role === "admin" ? button("Send reminders now", sendReminders) : null), body);
  await load();
}
