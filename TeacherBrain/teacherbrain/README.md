# TeacherBrain

Use Python 3.12. Run these commands from the teacherbrain folder. The app uses its own SQLite database. This package does not import Supabase or include records from older previews.

## Local setup

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m flask init
python -m flask run
```

On Windows use `py -3.12 -m venv .venv` and `.venv\Scripts\Activate.ps1` in PowerShell. Gunicorn deployment and the browser test use Linux.

Open http://127.0.0.1:5000/register. Choose Teacher or Student. To grant admin privileges, register an account you control, verify its owner and run `python -m flask admin your-email@example.org` in the same environment. Administrators can manage roles in People. Changing a role retains historical courses and enrollment records.

For a separate fictional school, run `python demo.py` once. The script refuses to overwrite demo.sqlite. Save the printed demo password and run `DATABASE=demo.sqlite python -m flask run` on Linux. Use teacher@example.org, student@example.org or admin@example.org. Never use the demo database for real students.

## Class workflows

1. A teacher creates a course, opens Manage class and enrolls existing students by email. Separate multiple addresses with commas. Enrollment is course specific.
2. Select a date and click Load date before marking attendance. There is one register per course per day. Saving again edits the register. Unmarked clears the mark. Late counts as present. Excused days are excluded.
3. Open course content to share an HTTPS meeting URL or publish a lesson, assignment, quiz or file. Each quiz is one four-choice question with one attempt. Files can be PDF, UTF-8 text or Markdown up to 5 MiB. Removing a meeting URL hides it in the LMS. The meeting provider controls access to copied links.
4. Students can mark lessons complete, submit written work once, download files and see their own marks. Late submissions are accepted and timestamped in UTC.
5. Teachers grade submissions from the course or Assignments page. Performance averages graded quizzes and assignments equally. Removing enrollment revokes access and hides submissions from the active list. Re-enrollment restores history.

## Google sign-in

Create a Web application client in Google Auth Platform. Register http://127.0.0.1:5000/callback for local use and the exact HTTPS /callback URL for each hosted deployment. Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET on the server or point GOOGLE_JSON to a private client file. Local development can use google-oauth.json beside app.py. Never put secrets under static/ or in Git. For hosted use set GOOGLE_REDIRECT_URI explicitly. Start sign-in in a browser tab.

New Google accounts select Teacher or Student once. Existing email accounts sign in with their password and use Connect Google with the same verified email. Admin cannot be selected at signup.

## Tests

```sh
python -m pytest -q
python -m pip install playwright
python -m playwright install chromium
python browser_check.py
```

The browser test uses a temporary database, two Gunicorn workers and separate browser contexts. It uses system Chromium when installed. Run tests without production secrets. Automated tests simulate Google callbacks and outgoing email.

## Production checklist

Use one Linux host, a persistent local disk and an HTTPS reverse proxy. SQLite files must be outside the public directory. Set the following values in the hosting service's private environment. Do not copy production credentials into a demo environment.

| Setting | Value |
|---|---|
| PRODUCTION | 1 |
| PUBLIC_HOST | Exact host name, without scheme or path |
| SECRET_KEY | Stable random value of at least 32 characters, generated with a secure password manager |
| DATABASE | Absolute path on persistent disk, e.g. /srv/teacherbrain/data/school.sqlite |
| SMTP_HOST, SMTP_PORT | Mail server with STARTTLS, default port 587 |
| MAIL_FROM | Verified sender address |
| SMTP_USER, SMTP_PASSWORD | Mail credentials when required |
| GOOGLE_REDIRECT_URI | https://your-host/callback, if using Google |
| TRUST_ONE_PROXY | 1 only behind a single trusted proxy that overwrites incoming forwarded headers |

With SMTP configured, email signups require an eight-digit code before access. Password reset uses the same delivery channel. Codes expire in ten minutes or after five incorrect attempts. If SMTP is missing, local evaluation uses immediate signup and disables password reset. Production startup requires mail configuration. The application limits login requests per email and source IP. Set proxy headers correctly to avoid grouping every client under a single IP.

Create the database directory with restricted permissions and run `sh start.sh` behind the proxy. The health path is /health. Forward the original Host and HTTPS scheme. Keep the application port private. Use a request size limit of at least 6 MiB. Avoid logging callback query strings. Confirm delivery to a real mailbox, test Google sign-in and verify role assignment before inviting users.

Run `python -m flask backup /private/backups/school-YYYY-MM-DD.sqlite` with a new filename. This checks database integrity and foreign keys. Schedule encrypted off-host backups. Before an upgrade take a backup, then run `python -m flask init` for additive schema changes. To restore, stop writers, set DATABASE to a fresh copy of the snapshot, rotate SECRET_KEY to invalidate old sessions and run init. Check /health and sample enrollment and grade data before reopening the service.

### Limits

Teacher registration is open by design. Restrict access at the organizational level if the school requires approved teachers. File validation checks type and structure only. Add malware scanning before accepting untrusted public uploads. Set retention rules for student data, test real mail and OAuth, and load-test expected class sizes before public use. Large multi-host deployments require a shared database and storage migration.
