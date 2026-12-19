import sqlite3, io
import pytest
from pypdf import PdfWriter
from flask import redirect
import app as module
from app import app


@pytest.fixture(autouse=True)
def school(tmp_path, monkeypatch):
    path = str(tmp_path / "school.sqlite")
    for key, value in dict(
        DATABASE=path, MAIL_ENABLED=False, TESTING=True, SESSION_COOKIE_SECURE=False
    ).items():
        monkeypatch.setitem(app.config, key, value)
    for _ in range(2):
        assert app.test_cli_runner().invoke(args=["init"]).exit_code == 0
    with sqlite3.connect(path) as d:
        d.executescript("""
        insert into users(name,email,role) values('A','a@test.org','teacher'),('B','b@test.org','teacher'),('One','one@test.org','student'),('Two','two@test.org','student'),('Admin','admin@test.org','admin');
        insert into courses(owner,title,description) values(1,'Math',''),(1,'Science',''),(2,'Private','');
        insert into roster values(1,3),(2,3),(3,4);
        insert into items(course,kind,title,body) values(1,'Assignment','First','Instructions'),(2,'Assignment','Second','Instructions');
        insert into results(item,student,score,response) values(1,3,90,'First answer'),(2,3,40,'Second answer');
        """)
    return path


def client(uid=None):
    c = app.test_client()
    with c.session_transaction() as s:
        if uid:
            s["uid"] = uid
        s["csrf"] = "test"
    return c


def post(c, path, **data):
    with c.session_transaction() as s:
        data["csrf"] = s["csrf"]
    return c.post(path, data=data, follow_redirects=True)


@pytest.mark.parametrize("role", ["teacher", "student"])
def test_password(role):
    c = client()
    credentials = dict(email="new@test.org", password="example-password")
    assert post(c, "/register", name="Test", **credentials).status_code == 400
    assert (
        post(c, "/register", name="Test", role="admin", **credentials).status_code
        == 400
    )
    expected = (role.upper() + " WORKSPACE").encode()
    assert expected in post(c, "/register", name="Test", role=role, **credentials).data
    post(c, "/logout")
    assert expected in post(c, "/login", role="admin", **credentials).data
    assert c.get("/people").status_code == 403


def test_mail(monkeypatch):
    monkeypatch.setitem(app.config, "MAIL_ENABLED", True)
    codes = []
    monkeypatch.setattr(
        module, "send_code", lambda _, code, purpose: codes.append(code)
    )
    c = client()
    email = "new@example.org"
    assert (
        b"Verify email"
        in post(
            c,
            "/register",
            email=email,
            name="New",
            password="example-pass",
            role="teacher",
        ).data
    )
    assert c.get("/").location == "/login"
    assert b"Invalid code" in post(c, "/verify", code="wrong").data
    assert b"TEACHER WORKSPACE" in post(c, "/verify", code=codes[0]).data
    reset = client()
    assert b"Reset password" in post(reset, "/forgot", email=email).data
    assert (
        b"TEACHER WORKSPACE"
        in post(reset, "/verify", password="second-password", code=codes[1]).data
    )
    assert c.get("/").location == "/login"
    c.get("/login")
    assert (
        b"TEACHER WORKSPACE"
        not in post(c, "/login", email=email, password="example-pass").data
    )
    assert (
        b"TEACHER WORKSPACE"
        in post(c, "/login", email=email, password="second-password").data
    )
    assert reset.get("/verify").location == "/login"


def test_limits():
    c = client()
    for _ in range(15):
        assert (
            post(c, "/login", email="bad@example.org", password="none").status_code
            == 200
        )
    assert (
        post(c, "/login", email="bad@example.org", password="none").status_code == 429
    )


def test_files():
    t = client(1)

    def upload(name, buf):
        return post(
            t,
            "/course/1/publish",
            kind="Material",
            title="Study",
            file=(io.BytesIO(buf), name),
        )

    for name, content in [
        ("x.pdf", b"%PDF-junk"),
        ("x.txt", b"\0"),
        ("x.md", b"\xff"),
        ("x.exe", b"hello"),
        ("x.txt", b"a" * 5242881),
    ]:
        assert upload(name, content).status_code == 400
    assert upload("x.txt", b"a" * 6300000).status_code == 413
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    stream = io.BytesIO()
    writer.write(stream)
    assert upload("doc.pdf", stream.getvalue()).status_code == 200
    r = client(3).get("/file/3")
    assert r.data == stream.getvalue() and r.headers["Content-Disposition"].startswith(
        "attachment"
    )
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    for i in [2, 4]:
        assert client(i).get("/file/3").status_code == 403
    for name in ["notes.txt", "notes.md"]:
        assert upload(name, b"hello").status_code == 200


def test_roster():
    t = client(1)
    assert b"First answer" in t.get("/browse/Assignment").data
    post(t, "/course/1/publish", kind="Remove", student="3")
    assert b"First answer" not in t.get("/course/1").data
    assert post(t, "/respond/1", student="3", score="50").status_code == 404
    assert client(3).get("/course/1").status_code == 403
    post(
        t,
        "/course/1/publish",
        kind="Enroll",
        email="one@test.org,two@test.org,one@test.org",
    )
    assert b"First answer" in t.get("/course/1").data
    assert b"two@test.org" in t.get("/course/1/students").data
    assert b"two@test.org" not in t.get("/course/2/students").data
    assert post(t, "/respond/1", student="3", score="101").status_code == 400


def test_validation():
    c = client(1)
    assert c.get("/health").json == {"status": "ok"}
    for u in [
        "http://example.org",
        "https://",
        "https://user@bad.example.org",
        "https://bad.example.org:99999",
    ]:
        assert (
            post(
                c,
                "/course/1/publish",
                kind="Lesson",
                title="Test",
                body="Sample",
                video=u,
            ).status_code
            == 400
        )
    assert (
        post(
            c,
            "/course/1/publish",
            kind="Lesson",
            title="<b>Text</b>",
            body="Sample",
            video="https://example.org/lesson",
        ).status_code
        == 200
    )
    assert b"&lt;b&gt;Text&lt;/b&gt;" in client(3).get("/course/1").data
    assert post(client(3), "/respond/3").status_code == 200
    assert post(client(3), "/respond/3").status_code == 409


def test_privacy():
    t = client(1)
    for uid in (2, 3, 4):
        c = client(uid)
        for action in ["students", "link", "publish"]:
            assert (
                post(c, "/course/1/" + action, kind="Remove", student="3").status_code
                == 403
            )
        assert c.get("/course/1/students").status_code == 403
    assert t.post("/create").status_code == 400
    assert b"Private" not in t.get("/").data
    assert b"First answer" not in client(2).get("/browse/Assignment").data
    assert post(client(5), "/people", user="5", role="student").status_code == 400
    assert post(client(5), "/people", user="4", role="teacher").status_code == 200
    assert b"TEACHER WORKSPACE" in client(4).get("/").data


def test_attendance():
    def mark(cid, status, student="3"):
        return post(
            client(1), f"/course/{cid}/students?day=2025-01-01", **{student: status}
        ).status_code

    assert mark(1, "Absent") == 200 and mark(2, "Present") == 200
    assert mark(1, "Present", "4") == 403 and mark(1, "Invalid") == 400
    s = client(3)
    math = s.get("/course/1?student=4").data
    assert (
        b"90 / 100" in math
        and b"0 of 1 classes attended" in math
        and b"40 / 100" not in math
    )
    assert b"1 of 1 classes attended" in s.get("/course/2").data
    assert mark(1, "Late") == 200 and b"1 of 1 classes" in s.get("/course/1").data
    assert mark(1, "Excused") == 200 and b"0 of 0 classes" in s.get("/course/1").data
    assert mark(1, "") == 200 and b"2025-01-01" not in s.get("/course/1").data
    assert client(1).get("/course/1/students?day=3000-01-01").status_code == 400


def test_live():
    t = client(1)
    path = "/course/1/link"
    for name in ["alpha", "beta"]:
        url = "https://example.org/" + name
        post(t, path, url=url)
        assert url.encode() in client(3).get("/").data
        assert url.encode() not in client(3).get("/course/2").data
        assert url.encode() not in client(4).get("/").data
    post(t, path, url="javascript:alert(1)")
    assert url.encode() in client(3).get("/").data
    post(t, path, remove="yes")
    assert url.encode() not in client(3).get("/").data


def test_quiz():
    post(
        client(1),
        "/course/1/publish",
        kind="Quiz",
        title="Sample",
        body="Question",
        answer="2",
        **dict(zip("1234", "abcd")),
    )
    assert b'name="answer"' not in client(3).get("/course/1").data
    assert post(client(3), "/respond/3", response="5").status_code == 400
    assert b"Correct" in post(client(3), "/respond/3", response="2").data
    assert post(client(3), "/respond/3", response="1").status_code == 409
    assert b"95%" in client(3).get("/course/1").data


class Google:
    def __init__(self):
        self.info = dict(sub="1234", email="new@example.org", email_verified=True)

    def authorize_redirect(self, *args, **kwargs):
        return redirect("/provider")

    def authorize_access_token(self):
        return {"userinfo": self.info}


@pytest.mark.parametrize("role", ["student", "teacher"])
def test_google(monkeypatch, role):
    google = Google()
    monkeypatch.setattr(module, "google", google)
    c = client()
    assert c.get("/google").location == "/provider"
    google.info["email_verified"] = False
    assert c.get("/callback").status_code == 403
    google.info["email_verified"] = True
    assert b"Are you a teacher" in c.get("/callback", follow_redirects=True).data
    assert post(c, "/choose-role", role="admin").status_code == 400
    expected = (role.upper() + " WORKSPACE").encode()
    assert expected in post(c, "/choose-role", role=role).data
    assert expected in client().get("/callback", follow_redirects=True).data
    assert c.get("/choose-role").location == "/"


def test_google_link(monkeypatch):
    google = Google()
    monkeypatch.setattr(module, "google", google)
    c = client()
    post(
        c,
        "/register",
        name="New",
        email=google.info["email"],
        password="example-password",
        role="teacher",
    )
    assert client().get("/callback").location == "/login"
    assert c.get("/").status_code == 200
    with c.session_transaction() as s:
        csrf = s["csrf"]
    assert (
        c.post(
            "/connect-google", data=dict(csrf=csrf, password="example-password")
        ).location
        == "/provider"
    )
    assert c.get("/callback").location == "/"
    assert b"TEACHER WORKSPACE" in client().get("/callback", follow_redirects=True).data
