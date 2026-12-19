// Page routing and the header. Each screen lives in views/.

import { onSessionLost, post, refreshSession, session } from "./api.js";
import { attempt, fill, go, h } from "./dom.js";
import { myBooks } from "./views/account.js";
import { activity, closedDays, staff } from "./views/admin.js";
import { changePassword, signIn } from "./views/auth.js";
import { books } from "./views/books.js";
import { catalogue } from "./views/catalogue.js";
import { desk } from "./views/desk.js";
import { loans } from "./views/loans.js";
import { members } from "./views/members.js";
import { reports } from "./views/reports.js";

const STAFF = ["librarian", "admin"];

// `roles`: who may open the page (none listed means everyone). `tab`: shown in the header.
const ROUTES = {
  catalogue: { title: "Catalogue", view: catalogue, tab: true },
  me: { title: "My books", view: myBooks, tab: true, roles: ["member"] },
  desk: { title: "Desk", view: desk, tab: true, roles: STAFF },
  members: { title: "Members", view: members, tab: true, roles: STAFF },
  books: { title: "Books", view: books, tab: true, roles: STAFF },
  loans: { title: "Loans", view: loans, tab: true, roles: STAFF },
  reports: { title: "Reports", view: reports, tab: true, roles: STAFF },
  closed: { title: "Closed days", view: closedDays, tab: true, roles: STAFF },
  staff: { title: "Staff", view: staff, tab: true, roles: ["admin"] },
  activity: { title: "Activity", view: activity, tab: true, roles: ["admin"] },
  signin: { title: "Sign in", view: signIn },
  password: { title: "Password", view: changePassword, roles: ["member", ...STAFF] },
};

const allowed = (route) => !route.roles || route.roles.includes(session.user?.role);

function home() {
  if (!session.user) return "catalogue";
  return session.user.role === "member" ? "me" : "desk";
}

function drawHeader(current) {
  const user = session.user;
  const locked = Boolean(user?.must_change_password);

  fill(document.getElementById("tabs"), locked ? [] : Object.entries(ROUTES)
    .filter(([, route]) => route.tab && allowed(route))
    .map(([name, route]) => h("a", {
      href: `#/${name}`, class: name === current ? "tab active" : "tab",
      "aria-current": name === current ? "page" : undefined,
    }, route.title)));

  const signOut = () => attempt(async () => {
    await post("/api/auth/logout");
    go("#/catalogue");
  });
  fill(document.getElementById("userArea"), user ? [
    h("span", { class: "user-name" }, user.name, h("small", {}, user.code)),
    locked ? null : h("a", { href: "#/password", class: "head-link" }, "Password"),
    h("button", { type: "button", class: "head-link", onClick: signOut }, "Sign out"),
  ] : h("a", { href: "#/signin", class: "head-link strong" }, "Sign in"));
}

function render() {
  const [path, query] = location.hash.replace(/^#\/?/, "").split("?");
  let [name, id] = path.split("/");
  if (session.user?.must_change_password) name = "password";
  if (!Object.hasOwn(ROUTES, name)) name = home();
  if (!allowed(ROUTES[name])) name = session.user ? home() : "signin";
  const route = ROUTES[name];

  document.title = `${route.title} · Bibliotheca`;
  document.querySelectorAll("dialog").forEach((box) => box.close());
  drawHeader(name);
  // A fresh panel each time, so a late reply for the previous page has nowhere to draw.
  const panel = h("section", { class: "panel active" });
  fill(document.getElementById("view"), panel);
  attempt(() => route.view(panel, { id, params: new URLSearchParams(query) }));
}

window.addEventListener("hashchange", render);
onSessionLost(render);
attempt(refreshSession).then(render);
