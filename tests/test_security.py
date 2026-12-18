"""Who can do what, and what bad input does."""

import pytest
from conftest import ADMIN_FIRST_PASSWORD, PASSWORD, Client, make_app

PRIVATE = [
    ("GET", "/api/me"), ("GET", "/api/members"), ("GET", "/api/members/1"), ("GET", "/api/loans"),
    ("GET", "/api/report"), ("GET", "/api/audit"), ("GET", "/api/staff"), ("GET", "/api/export/members.csv"),
    ("GET", "/api/desk/member/STU001"), ("GET", "/api/loans/lookup?barcode=C1"), ("GET", "/api/isbn/9780132350884"),
]
CHANGES = [
    ("POST", "/api/books"), ("PATCH", "/api/books/1"), ("DELETE", "/api/books/1"), ("POST", "/api/books/1/copies"),
    ("PATCH", "/api/copies/1"), ("POST", "/api/issue"), ("POST", "/api/loans/1/return"),
    ("POST", "/api/loans/1/renew"), ("POST", "/api/holds"), ("DELETE", "/api/holds/1"), ("POST", "/api/members"),
    ("PATCH", "/api/members/1"), ("POST", "/api/members/1/password"), ("POST", "/api/members/1/payments"),
    ("POST", "/api/charges/1/waive"), ("POST", "/api/staff"), ("POST", "/api/books/import"),
    ("POST", "/api/members/import"), ("POST", "/api/reminders"),
]


@pytest.mark.parametrize("method,url", PRIVATE + CHANGES)
def test_signed_out_visitors_get_nothing(anonymous, method, url):
    response = anonymous.request(method, url, json={} if method != "GET" else None)
    assert response.status_code == 401, (url, response.get_json())


MEMBER_MAY = {"/api/me", "/api/loans/1/renew", "/api/holds", "/api/holds/1"}


@pytest.mark.parametrize("method,url", [r for r in PRIVATE + CHANGES if r[1] not in MEMBER_MAY])
def test_members_cannot_use_staff_functions(member_client, method, url):
    browser, _ = member_client()
    response = browser.request(method, url, json={} if method != "GET" else None)
    assert response.status_code == 403, (url, response.get_json())


def test_members_cannot_touch_each_others_records(add_book, member_client, issue):
    book = add_book("C1")
    _, owner = member_client()
    intruder, _ = member_client()
    loan = issue(owner, "C1").get_json()["loan"]
    assert intruder.post(f"/api/loans/{loan['id']}/renew").status_code == 404
    waiting, _ = member_client()
    hold = waiting.post("/api/holds", {"book_id": book["id"]}).get_json()["hold"]
    assert intruder.delete(f"/api/holds/{hold['id']}").status_code == 404


def test_public_catalogue_shows_no_borrowers(anonymous, add_book, add_member, issue):
    add_book("C1")
    issue(add_member(name="Private Person", code="SECRET9"), "C1")
    text = anonymous.get("/api/books").get_data(as_text=True)
    assert "Private Person" not in text and "SECRET9" not in text and "barcode" not in text


def test_changes_need_the_csrf_token(admin):
    body = {"title": "T", "author": "A", "genre": "G", "price": 1, "barcodes": "Z1"}
    assert admin.http.post("/api/books", json=body).status_code == 403
    assert admin.http.post("/api/books", json=body, headers={"X-CSRF-Token": "guess"}).status_code == 403
    assert admin.post("/api/books", body).status_code == 201


def test_no_other_website_is_allowed_to_call_the_api(anonymous):
    response = anonymous.get("/api/books", headers={"Origin": "https://evil.example"})
    assert "Access-Control-Allow-Origin" not in response.headers
    assert "script-src 'self'" in response.headers["Content-Security-Policy"]


@pytest.mark.parametrize("change", [
    {"price": "nan"}, {"price": "Infinity"}, {"price": -500}, {"price": "abc"}, {"price": True},
    {"price": "1.234"}, {"price": None}, {"title": 7}, {"title": "a\u0000b"}, {"title": "x" * 251},
    {"barcodes": [7]}, {"barcodes": "CS/01"}, {"barcodes": []}, {"isbn": "1234567890"},
])
def test_bad_book_input_is_refused_and_the_catalogue_keeps_working(admin, change):
    body = {"title": "T", "author": "A", "genre": "G", "price": 10, "barcodes": "Z1", **change}
    response = admin.post("/api/books", body)
    assert response.status_code == 400, response.get_json()
    assert admin.get("/api/books").get_json()["total"] == 0


@pytest.mark.parametrize("body", [[1, 2], "text", 5, None])
def test_non_object_bodies_are_a_clean_400(admin, body):
    response = admin.request("POST", "/api/issue", json=body)
    assert response.status_code == 400 and "error" in response.get_json()


@pytest.mark.parametrize("query", ["%", "_", "\\", "' OR 1=1 --", "%00", "x" * 500])
def test_searching_for_odd_text_matches_nothing_and_never_errors(anonymous, add_book, query):
    add_book("C1", title="Plain")
    response = anonymous.get("/api/books", headers={}) if query == "" else anonymous.http.get(
        "/api/books", query_string={"q": query})
    assert response.status_code == 200
    assert response.get_json()["total"] in (0, 1 if query == "%00" else 0)


def test_new_accounts_must_change_their_password_first(app, add_member):
    member = add_member()
    browser = Client(app)
    assert browser.login(member["code"], member["password"]).status_code == 200
    assert browser.get("/api/me").status_code == 403
    short = browser.post("/api/auth/password", {"current_password": member["password"], "new_password": "short"})
    assert short.status_code == 400


def test_five_wrong_passwords_lock_the_account(app, admin):
    browser = Client(app)
    for _ in range(5):
        assert browser.login("admin", "wrong-password").status_code == 401
    assert browser.login("admin", PASSWORD).status_code == 401  # right password, but locked
    assert browser.login("nobody", "whatever").get_json() == browser.login("admin", "x").get_json()


def test_changing_the_password_signs_out_other_browsers(app, admin):
    other = Client(app)
    assert other.login("admin", PASSWORD).status_code == 200
    assert other.get("/api/report").status_code == 200
    admin.post("/api/auth/password", {"current_password": PASSWORD, "new_password": "another-password"})
    assert other.get("/api/report").status_code == 401
    assert admin.get("/api/report").status_code == 200


def test_disabling_a_member_signs_them_out(admin, member_client):
    browser, member = member_client()
    assert browser.get("/api/me").status_code == 200
    admin.patch(f"/api/members/{member['id']}", {"active": False})
    assert browser.get("/api/me").status_code == 401


def test_the_first_admin_password_is_temporary(app):
    browser = Client(app)
    assert browser.login("admin", ADMIN_FIRST_PASSWORD).get_json()["user"]["must_change_password"] is True


def test_hosted_deployment_without_a_database_says_so(tmp_path):
    from library import create_app
    app = create_app({"VERCEL": "1", "DATABASE_URL": "", "POSTGRES_URL": "", "SECRET_KEY": ""})
    response = app.test_client().get("/")
    assert response.status_code == 503 and "DATABASE_URL" in response.get_json()["error"]
    assert make_app(tmp_path)
