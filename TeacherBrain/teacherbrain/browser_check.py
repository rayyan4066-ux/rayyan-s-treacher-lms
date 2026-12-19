"""Run from this directory. Uses a fresh local database and a private loopback port."""

import os, tempfile, subprocess, sys, socket, shutil, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

python = os.environ.get("LMS_PYTHON", sys.executable)


def run(base, env):
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=shutil.which("chromium"))
        errors = []

        def page(width):
            t = browser.new_page(viewport=dict(width=width, height=840))
            t.set_default_timeout(5000)
            t.on("pageerror", lambda e: errors.append(str(e)))
            t.on(
                "response",
                lambda r: errors.append((r.status, r.url)) if r.status >= 400 else None,
            )
            return t

        def layout(t):
            assert t.evaluate("document.documentElement.scrollWidth<=innerWidth"), t.url

        def submit(t, form):
            with t.expect_navigation():
                form.locator("button").first.click()
            layout(t)

        def signup(name, role, width):
            t = page(width)
            t.goto(base + "/register")
            layout(t)
            t.check("[value=" + role + "]")
            t.fill("[name=name]", name)
            t.fill("[name=email]", name + "@example.org")
            t.fill("[name=password]", "test-password")
            submit(t, t.locator("article form"))
            expect(t.locator("main")).to_contain_text(role.upper() + " WORKSPACE")
            return t

        t = signup("Tutor", "teacher", 1280)
        s = signup("Learner", "student", 375)
        a = signup("Manager", "student", 390)
        subprocess.run(
            [python, "-m", "flask", "admin", "manager@example.org"], env=env, check=True
        )
        a.goto(base + "/people")
        layout(a)
        expect(a.locator("main")).to_contain_text("Tutor")
        t.locator(".hero summary").click()
        t.fill("[name=title]", "Geometry")
        submit(t, t.locator(".hero form"))
        t.fill("[name=url]", "https://example.org/class")
        submit(t, t.locator("#live form"))
        t.locator('a[href="/course/1/students"]').click()
        t.fill("[name=email]", "learner@example.org")
        submit(t, t.locator("form:has([name=email])"))
        t.locator(".mark select").select_option("Present")
        submit(t, t.locator("form:has(.mark)"))
        t.goto(base + "/course/1")
        for kind in ("Lesson", "Assignment", "Quiz", "Material"):
            box = (
                t.locator("details").filter(has=t.locator("[value=" + kind + "]")).first
            )
            box.locator("summary").click()
            box.locator("[name=title]").fill(kind + " test")
            if kind == "Material":
                box.locator("[type=file]").set_input_files(
                    dict(name="notes.txt", mimeType="text/plain", buffer=b"notes")
                )
            else:
                box.locator("[name=body]").fill("Practice")
            if kind == "Quiz":
                for i in range(1, 5):
                    box.locator('[name="' + str(i) + '"]').fill(str(i))
            submit(t, box.locator("form"))
        s.reload()
        expect(s.get_by_text("Join class")).to_have_count(1)
        s.locator(".card").click()
        layout(s)
        expect(s.locator(".myresults")).to_contain_text("1 of 1")
        submit(s, s.locator("#item1 form"))
        s.fill("#item2 textarea", "Student response")
        submit(s, s.locator("#item2 form"))
        s.check('#item3 [value="1"]')
        submit(s, s.locator("#item3 form"))
        with s.expect_download() as download:
            s.locator("#item4 a").click()
        assert download.value.path().read_bytes() == b"notes"
        t.reload()
        t.locator("#item2 summary").click()
        t.fill("[name=score]", "86")
        t.fill("[name=feedback]", "Well done")
        submit(t, t.locator("#item2 form"))
        s.reload()
        expect(s.locator(".myresults")).to_contain_text("93%")
        expect(s.locator("#item2")).to_contain_text("Well done")
        for user in (s, t, a):
            for route in (
                "/",
                "/browse/Assignment",
                "/browse/Quiz",
                "/browse/Material",
            ):
                user.goto(base + route)
                layout(user)
            submit(user, user.locator("header form"))
        assert not errors, errors
        browser.close()
        print("Browser workflows passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = dict(
            os.environ,
            DATABASE=str(Path(folder) / "browser.sqlite"),
            PRODUCTION="0",
            SMTP_HOST="",
            HTTPS="0",
            SECRET_KEY=os.urandom(32).hex(),
        )
        subprocess.run([python, "-m", "flask", "init"], env=env, check=True)
        server = subprocess.Popen(
            [
                python,
                "-m",
                "gunicorn",
                "--no-control-socket",
                "-b",
                f"127.0.0.1:{port}",
                "--workers",
                "2",
                "app:app",
            ],
            env=env,
        )
        try:
            base = f"http://127.0.0.1:{port}"
            for _ in range(50):
                try:
                    urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                        base + "/health", timeout=2
                    ).close()
                    break
                except OSError:
                    time.sleep(0.1)
            run(base, env)
        finally:
            server.terminate()
            server.wait(timeout=10)
