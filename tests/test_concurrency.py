"""Many requests at the same instant must not corrupt anything."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from conftest import PASSWORD, Client, give_back

N = 8


def at_once(app, calls):
    """Run each call on its own signed-in browser, all released together."""
    browsers = []
    for _ in calls:
        browser = Client(app)
        assert browser.login("admin", PASSWORD).status_code == 200
        browsers.append(browser)
    barrier = Barrier(len(calls))

    def run(pair):
        browser, call = pair
        barrier.wait()
        return call(browser).status_code

    with ThreadPoolExecutor(len(calls)) as pool:
        return Counter(pool.map(run, zip(browsers, calls)))


def post(url, body):
    return lambda browser: browser.post(url, body)


def test_one_copy_is_issued_only_once(app, add_book, add_member):
    add_book("C1")
    members = [add_member() for _ in range(N)]
    codes = at_once(app, [post("/api/issue", {"member_id": m["code"], "barcode": "C1"}) for m in members])
    assert codes == {201: 1, 409: N - 1}


def test_one_member_cannot_race_past_the_limit(app, add_book, add_member):
    for n in range(N):
        add_book(f"C{n}")
    member = add_member()
    codes = at_once(app, [post("/api/issue", {"member_id": member["code"], "barcode": f"C{n}"}) for n in range(N)])
    assert codes == {201: 3, 409: N - 3}


def test_books_added_together_are_all_kept(app, admin):
    bodies = [{"title": f"T{n}", "author": "A", "genre": "G", "price": 1, "barcodes": f"N{n}"} for n in range(N)]
    codes = at_once(app, [post("/api/books", body) for body in bodies])
    assert codes == {201: N}
    assert admin.get("/api/books").get_json()["total"] == N


def test_one_return_and_one_payment_are_recorded(app, admin, add_book, add_member, issue):
    add_book("C1")
    member = add_member()
    loan = issue(member, "C1").get_json()["loan"]
    codes = at_once(app, [post(f"/api/loans/{loan['id']}/return", {"condition": "damaged"})] * N)
    assert codes == {200: 1, 409: N - 1}
    codes = at_once(app, [post(f"/api/members/{member['id']}/payments", {"method": "cash"})] * N)
    assert codes == {201: 1, 409: N - 1}
    money = admin.get("/api/report").get_json()["money"]
    assert (money["charged"], money["collected"]) == (150, 150)


def test_one_returned_copy_is_offered_to_one_reservation(app, admin, add_book, add_member, issue):
    book = add_book("C1", "C2")
    one, two = add_member(), add_member()
    loans = [issue(one, "C1").get_json()["loan"], issue(two, "C2").get_json()["loan"]]
    waiting = add_member()
    assert admin.post("/api/holds", {"member_id": waiting["code"], "book_id": book["id"]}).status_code == 201
    codes = at_once(app, [post(f"/api/loans/{loan['id']}/return", {"condition": "good"}) for loan in loans])
    assert codes == {200: 2}
    statuses = sorted(c["status"] for c in admin.get("/api/books").get_json()["books"][0]["copies"])
    assert statuses == ["available", "held"]


def test_undoing_a_return_and_lending_the_copy_again_have_one_winner(app, admin, add_book, add_member, issue):
    add_book("C1")
    first, second = add_member(), add_member()
    target = issue(first, "C1").get_json()["loan"]["id"]
    give_back(admin, "C1")
    for _ in range(4):
        codes = at_once(app, [post(f"/api/loans/{target}/undo-return", {}),
                              post("/api/issue", {"member_id": second["code"], "barcode": "C1"})])
        assert codes[409] == 1 and codes[200] + codes[201] == 1, codes
        # whoever won, the copy is out on exactly one loan
        target = admin.get("/api/loans/lookup?barcode=C1").get_json()["loan"]["id"]
        assert give_back(admin, "C1").status_code == 200


def test_one_undo_and_one_void_are_recorded(app, admin, add_book, add_member, issue):
    add_book("C1", price=100)
    member = add_member()
    loan = issue(member, "C1").get_json()["loan"]
    give_back(admin, "C1", "damaged")
    receipt = admin.post(f"/api/members/{member['id']}/payments", {"method": "cash"}).get_json()["payment"]

    codes = at_once(app, [post(f"/api/payments/{receipt['id']}/void", {"reason": "typo"})] * N)
    assert codes == {200: 1, 409: N - 1}
    codes = at_once(app, [post(f"/api/loans/{loan['id']}/undo-return", {})] * N)
    assert codes == {200: 1, 409: N - 1}

    figures = admin.get("/api/report").get_json()["money"]
    assert (figures["charged"], figures["collected"], figures["voided"], figures["outstanding"]) == (0, 0, 150, 0)
    assert admin.get(f"/api/members/{member['id']}").get_json()["unpaid"] == 0


def test_the_same_day_closed_twice_at_once_is_recorded_once(app, admin):
    codes = at_once(app, [post("/api/closed-days", {"from": "2026-12-25", "reason": "Christmas"})] * 4)
    assert set(codes) <= {201, 409} and codes[201] >= 1, codes
    assert len(admin.get("/api/closed-days").get_json()["days"]) == 1
