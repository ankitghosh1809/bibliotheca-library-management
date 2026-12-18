import { get, post, session } from "../api.js";
import {
  add, attempt, button, field, fill, formDialog, h, input, label, latestOnly, money, pageHead, pager,
  searchBox, toast,
} from "../dom.js";

export async function catalogue(root) {
  const grid = h("div", { class: "book-grid" });
  const below = h("div");
  const onlyFree = h("input", { type: "checkbox" });
  let page = 1;

  const load = latestOnly(
    () => {
      const query = new URLSearchParams({ q: search.box.value.trim(), page });
      if (onlyFree.checked) query.set("available", "1");
      return get(`/api/books?${query}`);
    },
    (data) => {
      fill(grid, data.books.map(card));
      fill(below, data.books.length ? null : h("p", { class: "empty-msg" }, "No books match."),
        pager(data, (to) => { page = to; return load(); }));
    },
  );
  const restart = () => { page = 1; return load(); };
  const search = searchBox("Search title, author, genre…", restart);
  onlyFree.addEventListener("change", () => attempt(restart));

  function reserveControl(book) {
    const role = session.user?.role;
    if (!role) return h("p", { class: "hint" }, h("a", { href: "#/signin" }, "Sign in"), " to reserve it.");
    if (role === "member") {
      return button("Reserve", async () => {
        await post("/api/holds", { book_id: book.id });
        toast("Reserved. See “My books” for its progress.");
      });
    }
    return button("Reserve for a member", () => {
      const code = input({ required: true, maxLength: 32 });
      formDialog(`Reserve “${book.title}”`, field("Member ID", code), "Reserve", async () => {
        await post("/api/holds", { book_id: book.id, member_id: code.value });
        toast("Reserved.");
      });
    });
  }

  function card(book) {
    const free = book.available_copies > 0;
    return h("article", { class: free ? "book-card" : "book-card unavailable" },
      h("span", { class: `book-status ${free ? "status-available" : "status-borrowed"}` },
        free ? "Available" : "Not on shelf"),
      h("div", { class: "book-id" }, `${book.available_copies} of ${book.total_copies} free`),
      h("h3", { class: "book-title" }, book.title),
      h("p", { class: "book-author" }, book.author),
      h("div", { class: "book-meta" },
        h("span", { class: "book-genre" }, book.genre),
        h("span", { class: "book-price" }, money(book.price))),
      book.copies ? h("div", { class: "chips" }, book.copies.map((copy) => // sent to staff only
        h("span", { class: `copy-chip copy-${copy.status}`, title: label(copy.status) }, copy.barcode))) : null,
      book.reservable ? h("div", { class: "card-action" }, reserveControl(book)) : null);
  }

  add(root, pageHead("Book Catalogue",
    h("label", { class: "toggle-wrap" }, onlyFree, h("span", { class: "toggle-track" }),
      h("span", { class: "toggle-label" }, "Available only")),
    search.element), grid, below);
  await load();
}
