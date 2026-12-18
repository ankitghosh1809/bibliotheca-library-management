import { del, get, patch, post } from "../api.js";
import {
  add, attempt, button, confirmDialog, csvPicker, downloadCsv, field, fill, form, formDialog, h, input, label,
  latestOnly, money, notice, pageHead, pager, plural, searchBox, section, select, skippedRows, submit, table, toast,
} from "../dom.js";

/** An input for several barcodes: the scanner's Enter adds a space instead of sending the form. */
function barcodesInput() {
  const box = input({ required: true, placeholder: "Scan each copy, or type codes separated by spaces" });
  box.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || !box.value || box.value.endsWith(" ")) return;
    event.preventDefault();
    box.value += " ";
  });
  return box;
}

function detailFields(book = {}) {
  const controls = {
    title: input({ required: true, maxLength: 250, value: book.title ?? "" }),
    author: input({ required: true, maxLength: 250, value: book.author ?? "" }),
    genre: input({ required: true, maxLength: 80, value: book.genre ?? "" }),
    price: input({ type: "number", required: true, min: "0", step: "0.01", value: book.price ?? "" }),
    isbn: input({ maxLength: 20, value: book.isbn ?? "" }),
  };
  const values = () => Object.fromEntries(Object.entries(controls).map(([name, box]) => [name, box.value]));
  return { controls, values };
}

function copyDialog(copy, reload) {
  if (copy.status === "on_loan") {
    notice(`Copy ${copy.barcode}`, h("p", {}, "This copy is on loan. Return it at the desk first."));
    return;
  }
  const status = select([["", "Choose…"], ["available", "Available (found or repaired)"], ["damaged", "Damaged"],
    ["lost", "Lost"], ["withdrawn", "Withdrawn"]], { value: "", required: true });
  formDialog(`Copy ${copy.barcode} is ${label(copy.status).toLowerCase()}`, field("Change it to", status), "Save",
    async () => {
      await patch(`/api/copies/${copy.id}`, { status: status.value });
      toast("Copy updated.");
      await reload();
    });
}

function editDialog(book, reload) {
  const { controls, values } = detailFields(book);
  formDialog("Edit book", [field("Title", controls.title), field("Author", controls.author),
    field("Genre", controls.genre), field("Price (₹)", controls.price), field("ISBN", controls.isbn, "optional")],
  "Save", async () => {
    await patch(`/api/books/${book.id}`, values());
    toast("Saved.");
    await reload();
  });
}

function copiesDialog(book, reload) {
  const barcodes = barcodesInput();
  formDialog(`Add copies of “${book.title}”`, field("Barcodes", barcodes), "Add", async () => {
    await post(`/api/books/${book.id}/copies`, { barcodes: barcodes.value });
    toast("Copies added.");
    await reload();
  });
}

export async function books(root) {
  const results = h("div");
  let page = 1;

  const load = latestOnly(
    () => get(`/api/books?${new URLSearchParams({ q: search.box.value.trim(), page })}`),
    (data) => fill(results,
      table(["Title", "Genre", "Price", "Copies", ""], data.books.map((book) => [
        [h("strong", {}, book.title),
          h("span", { class: "sub" }, book.author, book.isbn ? ` · ISBN ${book.isbn}` : "")],
        book.genre,
        money(book.price),
        h("div", { class: "chips" }, book.copies.map((copy) => h("button", {
          type: "button", class: `copy-chip copy-${copy.status}`, title: `${label(copy.status)}. Click to change.`,
          onClick: () => copyDialog(copy, load),
        }, copy.barcode))),
        h("div", { class: "btn-row" },
          button("Edit", () => editDialog(book, load)),
          button("Add copies", () => copiesDialog(book, load)),
          button("Remove", () => confirmDialog("Remove title",
            `Remove “${book.title}” from the catalogue? Its loan history is kept.`, "Remove", async () => {
              await del(`/api/books/${book.id}`);
              toast("Removed.");
              await load();
            }))),
      ]), "No books found."),
      pager(data, (to) => { page = to; return load(); })),
  );
  const search = searchBox("Title, author, ISBN or barcode…", () => { page = 1; return load(); });

  const { controls, values } = detailFields();
  controls.isbn.placeholder = "Scan the back cover";
  const barcodes = barcodesInput();

  async function lookUp() {
    if (!controls.isbn.value.trim()) throw new Error("Enter an ISBN first.");
    const found = await get(`/api/isbn/${encodeURIComponent(controls.isbn.value.trim())}`);
    for (const name of ["title", "author", "genre", "isbn"]) {
      if (found[name]) controls[name].value = found[name];
    }
    toast("Details filled in. Check them, then add the price and barcodes.");
  }
  controls.isbn.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    attempt(lookUp);
  });

  const addForm = form({ class: "form-card wide" }, async (element) => {
    const { book } = await post("/api/books", { ...values(), barcodes: barcodes.value });
    toast(`Added “${book.title}” with ${plural(book.total_copies, "copy", "copies")}.`);
    element.reset();
    await load();
  },
  h("h2", { class: "form-subtitle" }, "Add a book"),
  h("div", { class: "scan-row" }, field("ISBN", controls.isbn, "optional"), button("Look up", lookUp, "btn btn-outline")),
  h("div", { class: "form-grid" }, field("Title", controls.title), field("Author", controls.author),
    field("Genre", controls.genre), field("Price (₹)", controls.price)),
  field("Copy barcodes", barcodes),
  submit("Add to catalogue"));

  const importer = csvPicker("Import CSV", async (csv) => {
    const { added, skipped } = await post("/api/books/import", { csv });
    await load();
    notice(`${plural(added, "copy", "copies")} added`, skippedRows(skipped));
  });
  const template = button("CSV template", () => downloadCsv("books-template.csv", [
    ["barcode", "title", "author", "genre", "price", "isbn"],
    ["LIB101", "Clean Code", "Robert C. Martin", "Programming", "850", ""],
  ]), "btn btn-outline");

  add(root, pageHead("Books", template, importer),
    h("p", { class: "hint spaced" }, "In a CSV, give each physical copy its own row."),
    addForm,
    section("Catalogue", h("div", { class: "toolbar" }, search.element), results));
  await load();
}
