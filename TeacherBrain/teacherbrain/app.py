import os, re, sqlite3, json, secrets, io, time, hmac, ssl, smtplib
from datetime import date
from pathlib import Path
from email.message import EmailMessage
from urllib.parse import urlsplit
import click
from flask import (
    Flask,
    request,
    session,
    abort,
    g,
    flash,
    redirect,
    url_for,
    render_template,
    send_file,
)
from werkzeug.exceptions import HTTPException
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from authlib.integrations.flask_client import OAuth
from authlib.integrations.base_client.errors import OAuthError
from requests.exceptions import RequestException
from pypdf import PdfReader

app = Flask(__name__)
env = os.environ
prod = env.get("PRODUCTION") == "1"
if prod and (
    len(env.get("SECRET_KEY", "")) < 32
    or not all(
        env.get(k) for k in ("DATABASE", "SMTP_HOST", "MAIL_FROM", "PUBLIC_HOST")
    )
):
    raise RuntimeError(
        "Set a 32+ character SECRET_KEY, DATABASE, SMTP_HOST, MAIL_FROM and PUBLIC_HOST"
    )
app.config.update(
    SECRET_KEY=env.get("SECRET_KEY") or secrets.token_hex(32),
    DATABASE=env.get("DATABASE", "school.sqlite"),
    MAX_CONTENT_LENGTH=6 * 1024**2,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=prod or env.get("HTTPS") == "1",
    MAIL_ENABLED=bool(env.get("SMTP_HOST") and env.get("MAIL_FROM")),
    TRUSTED_HOSTS=[env["PUBLIC_HOST"]] if prod else None,
)
if prod and env.get("TRUST_ONE_PROXY") == "1":
    from werkzeug.middleware.proxy_fix import ProxyFix

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
google = None
path = Path(env.get("GOOGLE_JSON", Path(__file__).with_name("google-oauth.json")))
client = env.get("GOOGLE_CLIENT_ID")
secret = env.get("GOOGLE_CLIENT_SECRET")
if not client and not secret and path.is_file():
    web = json.loads(path.read_text())["web"]
    client, secret = web["client_id"], web["client_secret"]
if client and secret:
    google = OAuth(app).register(
        "google",
        client_id=client,
        client_secret=secret,
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile", "timeout": 12},
    )


def db():
    if "db" not in g:
        g.db = sqlite3.connect(app.config["DATABASE"], timeout=10)
        g.db.row_factory = sqlite3.Row
        g.db.execute("pragma foreign_keys=on")
    return g.db


def run(sql, *args):
    return db().execute(sql, args)


def one(sql, *args):
    return run(sql, *args).fetchone()


@app.teardown_appcontext
def close(error):
    if "db" in g:
        g.db.close()


@app.cli.command()
def init():
    db().executescript(Path(__file__).with_name("schema.sql").read_text())
    run("pragma journal_mode=wal")


@app.cli.command()
@click.argument("email")
def admin(email):
    if not run("update users set role='admin' where email=?", email.lower()).rowcount:
        raise click.ClickException("Register first")
    run("insert into events(action) values(?)", "CLI promoted " + email)
    db().commit()


@app.cli.command()
@click.argument("file", type=click.Path(path_type=Path))
def backup(file):
    if not one("select 1 from sqlite_master where name='users'"):
        raise click.ClickException("Uninitialized database")
    file.touch(mode=0o600, exist_ok=False)
    target = sqlite3.connect(file)
    try:
        db().backup(target)
        if (
            target.execute("pragma integrity_check").fetchone()[0] != "ok"
            or target.execute("pragma foreign_key_check").fetchone()
        ):
            raise click.ClickException("Backup integrity failed")
    finally:
        target.close()


def digest(text):
    return hmac.new(app.secret_key.encode(), text.encode(), "sha256").hexdigest()


def throttle(key, cap):
    now = int(time.time())
    bucket = digest(key)
    run("delete from limits where expires<=?", now)
    run(
        "insert into limits values(?,?,1) on conflict(bucket) do update set hits=hits+1",
        bucket,
        now + 600,
    )
    hits = one("select hits from limits where bucket=?", bucket)[0]
    db().commit()
    if hits > cap:
        abort(429, "Please wait ten minutes before trying again.")


def version(uid):
    v = one("select version from versions where uid=?", uid)
    return v[0] if v else 0


@app.before_request
def identity():
    session.setdefault("csrf", secrets.token_urlsafe())
    if request.method == "POST":
        if request.form.get("csrf") != session["csrf"]:
            abort(400, "Session expired. Refresh the page.")
        if request.endpoint in ("auth", "forgot", "connect"):
            throttle(str(request.remote_addr), 60)
            if "email" in request.form:
                throttle("email:" + request.form["email"].strip().lower(), 15)
    if request.endpoint in (
        "static",
        "auth",
        "forgot",
        "verify",
        "oauth",
        "callback",
        "choose_role",
        "health",
        None,
    ):
        return
    if not session.get("uid"):
        return redirect("/login")
    g.uid = session["uid"]
    g.user = one(
        "select id,name,email,role,google is not null linked from users where id=?",
        g.uid,
    )
    if not g.user or version(g.uid) != session.get("version", 0):
        session.clear()
        return redirect("/login")
    g.role = g.user["role"]
    g.staff = g.role in ("teacher", "admin")


@app.after_request
def protect(r):
    r.headers.update(
        {
            "Cache-Control": "private, no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self' https://accounts.google.com",
        }
    )
    return r


@app.errorhandler(HTTPException)
def error(e):
    return render_template("error.html", error=e), e.code


@app.get("/health")
def health():
    one("select id from users limit 1")
    one("select course from student_stats limit 1")
    return {"status": "ok"}


def field(key, size=120, optional=False):
    val = request.form.get(key, "").strip()
    if (not optional and not val) or len(val) > size:
        abort(400, "Invalid " + key)
    return val


def login(uid):
    session.clear()
    session.update(uid=uid, version=version(uid))
    return redirect("/")


def save(msg, path="/"):
    run("insert into events(actor,action) values(?,?)", g.uid, msg)
    db().commit()
    flash(msg)
    return redirect(path)


def create_user(email, name, role, password=None, sub=None):
    if role not in ("teacher", "student"):
        abort(400)
    row = run(
        "insert into users(email,name,role,password,google) values(?,?,?,?,?) on conflict do nothing",
        email,
        name,
        role,
        password,
        sub,
    )
    if not row.rowcount:
        abort(409, "Account already registered. Please sign in.")
    run(
        "insert into events(actor,action) values(?,?)",
        row.lastrowid,
        "Joined as " + role,
    )
    db().commit()
    return login(row.lastrowid)


def send_code(email, code, purpose):
    m = EmailMessage()
    m["From"] = env["MAIL_FROM"]
    m["To"] = email
    m["Subject"] = "TeacherBrain account verification"
    m.set_content(
        f"Your {purpose} code is {code}. It expires in 10 minutes. Never share it."
    )
    with smtplib.SMTP(
        env["SMTP_HOST"], int(env.get("SMTP_PORT", "587")), timeout=10
    ) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        if env.get("SMTP_USER"):
            smtp.login(env["SMTP_USER"], env["SMTP_PASSWORD"])
        smtp.send_message(m)


def challenge(email, purpose, data):
    throttle("mail:" + email, 4)
    now = int(time.time())
    token = secrets.token_urlsafe()
    code = f"{secrets.randbelow(100000000):08d}"
    run("delete from challenges where expires<=?", now)
    run(
        "insert into challenges values(?,?,?,?,?,?,0)",
        token,
        email,
        purpose,
        digest(token + code),
        json.dumps(data),
        now + 600,
    )
    db().commit()
    if data:
        try:
            send_code(email, code, purpose)
        except (OSError, ValueError, KeyError, smtplib.SMTPException):
            run("delete from challenges where id=?", token)
            db().commit()
            abort(503, "Email delivery failed. Please contact the administrator.")
    session.clear()
    session["challenge"] = token
    return redirect("/verify")


@app.route("/verify", methods=["GET", "POST"])
def verify():
    if not app.config["MAIL_ENABLED"]:
        abort(404)
    token = session.get("challenge")
    if not token:
        return redirect("/login")
    if request.method == "POST":
        run("begin immediate")
    row = one("select * from challenges where id=?", token)
    if not row or row["tries"] >= 5 or row["expires"] <= time.time():
        session.clear()
        flash("Code expired or locked. Start again.")
        return redirect("/login")
    reset = row["purpose"] == "reset"
    if request.method == "GET":
        return render_template("verify.html", reset=reset)
    data = json.loads(row["payload"])
    if not data or not hmac.compare_digest(
        row["digest"], digest(token + field("code", 8))
    ):
        run("update challenges set tries=tries+1 where id=?", token)
        db().commit()
        flash("Invalid code. Try again.")
        return redirect("/verify")
    run("delete from challenges where email=?", row["email"])
    if not reset:
        return create_user(row["email"], **data)
    password = request.form.get("password", "")
    if not 10 <= len(password) <= 256:
        abort(400, "Use 10–256 characters.")
    uid = data["uid"]
    run("update users set password=? where id=?", generate_password_hash(password), uid)
    run(
        "insert into versions values(?,1) on conflict(uid) do update set version=version+1",
        uid,
    )
    run("insert into events(actor,action) values(?,'Password reset')", uid)
    db().commit()
    return login(uid)


@app.route("/forgot", methods=["GET", "POST"])
def forgot():
    if not app.config["MAIL_ENABLED"]:
        abort(404)
    if request.method == "GET":
        return render_template("verify.html", forgot=True)
    email = field("email", 254).lower()
    u = one("select id from users where email=? and password is not null", email)
    return challenge(email, "reset", dict(uid=u[0]) if u else {})


@app.route("/login", methods=["GET", "POST"])
@app.route("/register", methods=["GET", "POST"])
def auth():
    signup = request.path == "/register"
    if request.method == "POST":
        email = field("email", 254).lower()
        password = request.form.get("password", "")
        u = one("select * from users where email=?", email)
        if signup:
            role = field("role")
            if role not in ("teacher", "student"):
                abort(400)
            if (
                not u
                and 10 <= len(password) <= 256
                and re.fullmatch(r"[a-z0-9._%+'-]+@[a-z0-9.-]+\.[a-z]{2,}", email)
            ):
                data = dict(
                    name=field("name", 60),
                    password=generate_password_hash(password),
                    role=role,
                )
                if app.config["MAIL_ENABLED"]:
                    return challenge(email, "registration", data)
                return create_user(email, **data)
        elif u and u["password"] and check_password_hash(u["password"], password):
            return login(u["id"])
        flash("Check your email and password. Existing users should sign in.")
    return render_template("auth.html", signup=signup, google=bool(google))


@app.post("/logout")
def logout():
    session.clear()
    return redirect("/login")


def start_google():
    try:
        return google.authorize_redirect(
            env.get("GOOGLE_REDIRECT_URI") or url_for("callback", _external=True),
            prompt="select_account",
        )
    except (OAuthError, RequestException):
        session.pop("link_user", None)
        flash("Google unavailable. Try again later.")
        return redirect("/login")


@app.get("/google")
def oauth():
    if not google:
        abort(404)
    session.pop("link_user", None)
    return start_google()


@app.post("/connect-google")
def connect():
    if not google:
        abort(404)
    u = one("select * from users where id=?", g.uid)
    if (
        u["google"]
        or not u["password"]
        or not check_password_hash(u["password"], request.form.get("password", ""))
    ):
        flash("Check your password and Google connection.")
        return redirect("/")
    session["link_user"] = g.uid
    return start_google()


@app.get("/callback")
def callback():
    if not google:
        abort(404)
    target = session.pop("link_user", None)
    try:
        info = google.authorize_access_token().get("userinfo") or {}
    except (OAuthError, RequestException, ValueError, KeyError):
        flash("Google sign-in expired or cancelled. Try again.")
        return redirect("/login")
    if (
        info.get("email_verified") is not True
        or not info.get("sub")
        or not info.get("email")
    ):
        abort(403)
    email = info["email"].lower()
    u = one("select id from users where google=?", info["sub"])
    if target:
        if target != session.get("uid") or version(target) != session.get("version"):
            abort(403)
        if (
            u
            or not run(
                "update users set google=? where id=? and email=? and google is null",
                info["sub"],
                target,
                email,
            ).rowcount
        ):
            flash("Choose the Google account matching your registered email.")
            return redirect("/")
        db().commit()
        flash("Google connected.")
        return redirect("/")
    if u:
        return login(u["id"])
    if one("select id from users where email=?", email):
        flash("Sign in with your password first and choose Connect Google.")
        return redirect("/login")
    session.clear()
    session["pending"] = dict(
        email=email,
        sub=info["sub"],
        name=(info.get("name") or email)[:120],
        expires=time.time() + 600,
    )
    return redirect("/choose-role")


@app.route("/choose-role", methods=["GET", "POST"])
def choose_role():
    if session.get("uid"):
        return redirect("/")
    pending = session.get("pending")
    if not pending or pending["expires"] <= time.time():
        return redirect("/login")
    if request.method == "GET":
        return render_template("choose_role.html", email=pending["email"])
    return create_user(
        pending["email"], pending["name"], field("role"), sub=pending["sub"]
    )


@app.route("/people", methods=["GET", "POST"])
def people():
    if g.role != "admin":
        abort(403)
    if request.method == "POST":
        role = field("role")
        u = one("select * from users where id=?", field("user"))
        if role not in ("admin", "teacher", "student") or not u or u["id"] == g.uid:
            abort(400)
        run("update users set role=? where id=?", role, u["id"])
        return save(u["email"] + " → " + role, "/people")
    return render_template(
        "people.html",
        users=run("select id,name,email,role from users order by name"),
        events=run(
            "select e.*,u.email from events e left join users u on e.actor=u.id order by e.rowid desc limit 100"
        ),
    )


def course(cid, staff=False):
    c = one(
        "select c.*,l.url from courses c left join class_links l on c.id=l.course where c.id=?",
        cid,
    )
    if not c:
        abort(404)
    if g.staff:
        if g.role != "admin" and c["owner"] != g.uid:
            abort(403)
    elif staff or not one(
        "select 1 from roster where student=? and course=?", g.uid, cid
    ):
        abort(403)
    return c


@app.post("/create")
def create():
    if not g.staff:
        abort(403)
    cid = run(
        "insert into courses(owner,title,description) values(?,?,?)",
        g.uid,
        field("title"),
        field("description", 1000, True),
    ).lastrowid
    return save("Course created", f"/course/{cid}")


def valid_https(url):
    try:
        p = urlsplit(url)
        return (
            p.scheme == "https"
            and p.hostname
            and "." in p.hostname
            and p.username is None
            and p.port != 0
            and not re.search(r"[\\\s\x00-\x1f]", url)
        )
    except ValueError:
        return False


@app.post("/course/<int:cid>/link")
def link(cid):
    course(cid, True)
    path = f"/course/{cid}#live"
    if request.form.get("remove") == "yes":
        run("delete from class_links where course=?", cid)
        return save(f"Link removed from course {cid}", path)
    url = field("url", 2048)
    if not valid_https(url):
        flash("Use a valid HTTPS meeting URL.")
        return redirect(path)
    run(
        "insert into class_links values(?,?) on conflict(course) do update set url=excluded.url",
        cid,
        url,
    )
    return save(f"Link shared with course {cid}", path)


kinds = ("Lesson", "Assignment", "Quiz", "Material")


@app.post("/course/<int:cid>/publish")
def publish(cid):
    course(cid, True)
    path = f"/course/{cid}"
    kind = field("kind")
    if kind == "Enroll":
        emails = list(
            dict.fromkeys(
                re.split(r"[,;\s]+", field("email", 10000).lower().strip(",; "))
            )
        )
        added = 0
        missing = []
        for email in emails:
            student = one(
                "select id from users where role='student' and email=?", email
            )
            if not student:
                missing.append(email)
            else:
                added += run(
                    "insert or ignore into roster values(?,?)", cid, student[0]
                ).rowcount
        if missing:
            flash("Ask these students to register first · " + ", ".join(missing)[:500])
        return save(
            f"Course {cid} · {added} added · {len(emails)-added-len(missing)} already enrolled",
            path + "/students",
        )
    if kind == "Remove":
        if not run(
            "delete from roster where course=? and student=?", cid, field("student")
        ).rowcount:
            abort(404)
        return save(f"Enrollment removed from course {cid}", path + "/students")
    if kind not in kinds:
        abort(400)
    video = due = options = answer = filename = ""
    if kind == "Lesson":
        video = field("video", 1000, True)
        if video and not valid_https(video):
            abort(400, "Use an HTTPS video link.")
    if kind == "Assignment":
        due = field("due", 10, True)
        if due:
            try:
                due = date.fromisoformat(due).isoformat()
            except ValueError:
                abort(400)
    if kind == "Quiz":
        choices = [field(str(i), 300) for i in range(1, 5)]
        if len(set(choices)) != 4:
            abort(400, "Choose four distinct answers.")
        options = json.dumps(choices)
        answer = field("answer")
        if answer not in ("1", "2", "3", "4"):
            abort(400)
    if kind == "Material":
        file = request.files["file"]
        filename = secure_filename(file.filename)
        data = file.read()
        ext = Path(filename).suffix.lower()
        if not data or len(data) > 5242880 or ext not in (".pdf", ".txt", ".md"):
            abort(400, "Choose a PDF, Markdown or text file up to 5 MiB.")
        if ext == ".pdf":
            if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-1024:]:
                abort(400, "Invalid PDF.")
            try:
                pdf = PdfReader(io.BytesIO(data), strict=True)
                if pdf.is_encrypted or "/Pages" not in pdf.root_object:
                    raise ValueError
            except Exception:
                abort(400, "Choose a readable, unencrypted PDF.")
        else:
            try:
                if b"\0" in data:
                    abort(400)
                data.decode()
            except UnicodeError:
                abort(400, "Use UTF-8 text.")
    item = run(
        "insert into items(course,kind,title,body,video,due,options,answer,filename) values(?,?,?,?,?,?,?,?,?)",
        cid,
        kind,
        field("title"),
        field("body", 20000, kind == "Material"),
        video,
        due,
        options,
        answer,
        filename,
    ).lastrowid
    if filename:
        run("insert into files values(?,?)", item, data)
    return save(f"{kind} published in course {cid}", path + f"#item{item}")


@app.get("/file/<int:i>")
def download(i):
    item = one("select * from items where id=? and kind='Material'", i)
    if not item:
        abort(404)
    course(item["course"])
    file = one("select data from files where item=?", i)
    if not file:
        abort(404)
    return send_file(
        io.BytesIO(file[0]), as_attachment=True, download_name=item["filename"]
    )


@app.post("/respond/<int:i>")
def respond(i):
    run("begin immediate")
    item = one("select * from items where id=?", i)
    if not item:
        abort(404)
    cid = item["course"]
    course(cid)
    kind = item["kind"]
    if g.staff:
        score = field("score", 3)
        if (
            kind != "Assignment"
            or not score.isascii()
            or not score.isdigit()
            or int(score) > 100
        ):
            abort(400)
        if not run(
            "update results set score=?,feedback=? where item=? and student=? and exists(select 1 from roster where course=? and student=results.student)",
            score,
            field("feedback", 2000, True),
            i,
            field("student"),
            cid,
        ).rowcount:
            abort(404)
        msg = "Grade saved"
    else:
        response = ""
        score = None
        msg = "Lesson completed"
        if kind == "Assignment":
            response = field("response", 20000)
            msg = "Assignment submitted"
        elif kind == "Quiz":
            response = field("response")
            if response not in ("1", "2", "3", "4"):
                abort(400)
            score = 100 if response == item["answer"] else 0
            msg = "Correct!" if score else "Incorrect answer"
        elif kind != "Lesson":
            abort(400)
        if not run(
            "insert or ignore into results(item,student,response,score) values(?,?,?,?)",
            i,
            g.uid,
            response,
            score,
        ).rowcount:
            abort(409, "Already submitted.")
    return save(msg, f"/course/{cid}#item{i}")


def summary(rows):
    counts = {
        k: sum(r[k] for r in rows) for k in ("present", "total", "points", "graded")
    }
    counts["students"] = len({r["student"] for r in rows})
    return counts


@app.route("/course/<int:cid>/students", methods=["GET", "POST"])
def classroom(cid):
    if request.method == "POST":
        run("begin immediate")
    c = course(cid, True)
    today = date.today().isoformat()
    try:
        day = date.fromisoformat(request.args.get("day", today)).isoformat()
    except ValueError:
        abort(400)
    if day > today:
        abort(400, "Choose today or an earlier date.")
    choices = ("Present", "Late", "Absent", "Excused")
    if request.method == "POST":
        members = {
            str(r[0]) for r in run("select student from roster where course=?", cid)
        }
        for key, status in request.form.items():
            if key == "csrf":
                continue
            if key not in members:
                abort(403)
            if status == "":
                run(
                    "delete from attendance where course=? and student=? and day=?",
                    cid,
                    key,
                    day,
                )
            elif status in choices:
                run(
                    "insert into attendance values(?,?,?,?) on conflict(course,student,day) do update set status=excluded.status",
                    cid,
                    key,
                    day,
                    status,
                )
            else:
                abort(400)
        return save(
            f"Attendance saved for {c['title']} · {day}",
            request.path + "?day=" + day + "#attendance",
        )
    rows = run(
        "select s.*,a.status from student_stats s left join attendance a on a.course=s.course and a.student=s.student and a.day=? where s.course=? order by s.name collate nocase,s.email",
        day,
        cid,
    ).fetchall()
    return render_template(
        "students.html",
        current=c,
        students=rows,
        stats=summary(rows),
        choices=choices,
        day=day,
        today=today,
    )


@app.get("/")
@app.get("/course/<int:cid>")
@app.get("/browse/<kind>")
def home(cid=None, kind=None):
    if kind and kind not in kinds:
        abort(404)
    run("begin")
    c = course(cid) if cid is not None else None
    scope = {
        "admin": "1",
        "teacher": "c.owner=:uid",
        "student": "c.id in (select course from roster where student=:uid)",
    }[g.role]
    params = dict(uid=g.uid, cid=cid, kind=kind)
    courses = (
        db()
        .execute(
            f"""select c.*,u.name,l.url,(select count(*) from items where course=c.id and kind='Lesson') lessons
    from courses c join users u on c.owner=u.id left join class_links l on l.course=c.id where {scope} order by c.id desc""",
            params,
        )
        .fetchall()
    )
    items = (
        db()
        .execute(
            f"""select i.*,c.title course_name,r.submitted,r.response,r.feedback,r.score from items i
    join courses c on c.id=i.course left join results r on r.item=i.id and r.student=:uid
    where {scope} and (:cid is null or c.id=:cid) and (:kind is null or i.kind=:kind)
    and (:kind is not null or :cid is not null or i.kind='Assignment') order by i.id""",
            params,
        )
        .fetchall()
    )
    stats = {}
    grades = []
    history = []
    overall = {}
    if not kind:
        if g.staff and not c:
            rows = (
                db()
                .execute(
                    f"select s.* from student_stats s join courses c on c.id=s.course where {scope}",
                    params,
                )
                .fetchall()
            )
            groups = {x["id"]: [] for x in courses}
            for r in rows:
                groups[r["course"]].append(r)
            stats = {k: summary(v) for k, v in groups.items()}
            overall = summary(rows)
        elif not g.staff:
            stats = {
                r["course"]: r
                for r in run("select * from student_stats where student=?", g.uid)
            }
            if c:
                history = run(
                    "select day,status from attendance where course=? and student=? order by day desc",
                    cid,
                    g.uid,
                ).fetchall()
    if g.staff and (c or kind == "Assignment"):
        grades = (
            db()
            .execute(
                f"""select r.*,u.name,u.email from results r join users u on u.id=r.student join items i on r.item=i.id
        join courses c on c.id=i.course join roster e on e.course=i.course and e.student=r.student
        where {scope} and (:cid is null or i.course=:cid) and i.kind='Assignment'""",
                params,
            )
            .fetchall()
        )
    return render_template(
        "home.html",
        current=c,
        courses=courses,
        items=items,
        stats=stats,
        overall=overall,
        kind=kind,
        kinds=kinds,
        grades=grades,
        history=history,
        google=bool(google),
        decode=json.loads,
        today=date.today().isoformat(),
    )
