import { post, session } from "../api.js";
import { add, field, form, go, h, input, pageHead, submit, toast } from "../dom.js";

export function signIn(root) {
  const username = input({ required: true, maxLength: 32, autocomplete: "username", autocapitalize: "characters" });
  const password = input({ type: "password", required: true, maxLength: 200, autocomplete: "current-password" });

  add(root, pageHead("Sign in"), form({ class: "form-card narrow stack" }, async () => {
    await post("/api/auth/login", { username: username.value, password: password.value });
    go("#/");
  },
  field("Member ID or staff username", username),
  field("Password", password),
  submit("Sign in"),
  h("p", { class: "hint" }, "First time here? Use the temporary password the library gave you. ",
    "If you've forgotten your password, ask at the desk for a new one.")));
  username.focus();
}

export function changePassword(root) {
  const current = input({ type: "password", required: true, maxLength: 200, autocomplete: "current-password" });
  const next = input({ type: "password", required: true, minLength: 8, maxLength: 200, autocomplete: "new-password" });
  const again = input({ type: "password", required: true, minLength: 8, maxLength: 200, autocomplete: "new-password" });
  const forced = session.user.must_change_password;

  add(root, pageHead(forced ? "Choose your own password" : "Change password"),
    form({ class: "form-card narrow stack" }, async () => {
      if (next.value !== again.value) throw new Error("The two new passwords don't match.");
      await post("/api/auth/password", { current_password: current.value, new_password: next.value });
      toast("Password changed.");
      go("#/");
    },
    forced ? h("p", { class: "notice info" }, "Your password is temporary. Set a new one to continue.") : null,
    field(forced ? "Temporary password" : "Current password", current),
    field("New password", next, "at least 8 characters"),
    field("New password again", again),
    submit("Save password")));
  current.focus();
}
