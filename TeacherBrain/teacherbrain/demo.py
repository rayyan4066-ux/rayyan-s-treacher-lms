import os, secrets, json
from pathlib import Path
from datetime import date, timedelta
from werkzeug.security import generate_password_hash
from app import app, run, db


def seed(path, password):
    path.touch(exist_ok=False, mode=0o600)
    app.config["DATABASE"] = str(path)
    with app.app_context():
        db().executescript(Path(__file__).with_name("schema.sql").read_text())
        for role, name in [
            ("teacher", "Maya Patel"),
            ("student", "Ali Raza"),
            ("admin", "Sam Lee"),
        ]:
            run(
                "insert into users(name,email,password,role) values(?,?,?,?)",
                name,
                role + "@example.org",
                generate_password_hash(password),
                role,
            )
        for n, name in enumerate(
            [
                "Sara Noor",
                "Mina Shah",
                "Omar Aziz",
                "Nadia Ali",
                "Bilal Ahmed",
                "Noah Kim",
                "Leila Khan",
                "Ivy Chen",
                "Eli Park",
                "Riya Roy",
            ]
        ):
            run(
                "insert into users(name,email) values(?,?)",
                name,
                f"learner{n+1}@example.org",
            )
        for cid, (
            title,
            lesson,
            body,
            task,
            question,
            options,
            answer,
            group,
            score,
        ) in enumerate(
            [
                (
                    "Visual design",
                    "Working with contrast",
                    "Use size, weight and color to create visual hierarchy.",
                    "Describe two ways to improve a poster.",
                    "Which pair has the strongest light-dark contrast?",
                    [
                        "Pink and red",
                        "Black and white",
                        "Blue and green",
                        "Yellow and orange",
                    ],
                    "2",
                    [4, 5, 6, 7, 8],
                    84,
                ),
                (
                    "Applied physics",
                    "Newton’s first law",
                    "An object maintains its velocity unless a net force acts on it.",
                    "Describe inertia during a bus ride.",
                    "Which quantity measures inertia?",
                    ["Mass", "Speed", "Time", "Temperature"],
                    "1",
                    [8, 9, 10, 11],
                    72,
                ),
                (
                    "Creative writing",
                    "Sensory detail",
                    "Use a concrete sound, scent or texture to place a reader inside a scene.",
                    "Write a paragraph using three senses.",
                    "Which sentence uses sound?",
                    [
                        "It was dark.",
                        "The wall was rough.",
                        "A bell rang.",
                        "The room was cold.",
                    ],
                    "3",
                    [5, 10, 11, 12, 13, 4],
                    96,
                ),
            ],
            1,
        ):
            run(
                "insert into courses(owner,title,description) values(1,?,?)",
                title,
                body,
            )
            item = run(
                "insert into items(course,kind,title,body) values(?,'Lesson',?,?)",
                cid,
                lesson,
                body,
            ).lastrowid
            if cid == 1:
                run("insert into results(item,student) values(?,2)", item)
            run(
                "insert into items(course,kind,title,body,due) values(?,'Assignment','Practice task',?,?)",
                cid,
                task,
                (date.today() + timedelta(days=cid * 3)).isoformat(),
            )
            run(
                "insert into items(course,kind,title,body,options,answer) values(?,'Quiz','Quick check',?,?,?)",
                cid,
                question,
                json.dumps(options),
                answer,
            )
            doc = run(
                "insert into items(course,kind,title,filename) values(?,'Material',?,'notes.txt')",
                cid,
                lesson + " notes",
            ).lastrowid
            run("insert into files values(?,?)", doc, body.encode())
            mark = run(
                "insert into items(course,kind,title,body) values(?,'Assignment','Opening reflection','Describe your goals for this class.')",
                cid,
            ).lastrowid
            for student in [2] + group:
                run("insert into roster values(?,?)", cid, student)
                run(
                    "insert into results(item,student,response,score) values(?,?,?,?)",
                    mark,
                    student,
                    "I want to apply what I learn to my own project.",
                    score if student == 2 else 55 + (student * 9 + cid * 7) % 45,
                )
                for offset in range(1, 6):
                    absent = (
                        offset < cid if student == 2 else (student + offset) % 7 < cid
                    )
                    run(
                        "insert into attendance values(?,?,?,?)",
                        cid,
                        student,
                        (date.today() - timedelta(days=offset)).isoformat(),
                        "Absent" if absent else "Present",
                    )
        db().commit()


if __name__ == "__main__":
    password = os.getenv("DEMO_PASSWORD") or secrets.token_urlsafe(14)
    seed(Path("demo.sqlite"), password)
    if not os.getenv("DEMO_PASSWORD"):
        print("Demo password", password)
