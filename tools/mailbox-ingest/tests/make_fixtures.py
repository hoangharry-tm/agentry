"""Regenerates the synthetic .eml fixtures (all content is fake). Run: python3 tests/make_fixtures.py"""
from pathlib import Path
import email.utils, datetime as dt

OUT = Path(__file__).parent / "fixtures"
DATE = email.utils.format_datetime(dt.datetime.now(dt.timezone.utc))


def eml(name, frm, subject, html=None, text=None, dkim=None, authres=True, extra=""):
    ar = ""
    if authres:
        res = f"dkim=pass header.i=@{dkim} header.s=s1" if dkim else "dkim=fail header.i=@evil.example"
        ar = f"Authentication-Results: mx.google.com;\r\n       {res};\r\n       spf=pass smtp.mailfrom={dkim or 'evil.example'}\r\n"
    parts = ""
    if html is not None:
        body = html
        ct = "text/html"
    else:
        body = text
        ct = "text/plain"
    msg = (f"{ar}From: {frm}\r\nTo: jobmail@example.com\r\nSubject: {subject}\r\nDate: {DATE}\r\n"
           f"Message-ID: <{name}@test>\r\nMIME-Version: 1.0\r\nContent-Type: {ct}; charset=utf-8\r\n\r\n{body}\r\n")
    (OUT / f"{name}.eml").write_text(msg)


def job(i, title, company, loc):
    return (f'<table><tr><td><a href="https://www.linkedin.com/comm/jobs/view/{i}/?trackingId=abc&refId=x&midToken=y">{title}</a></td></tr>'
            f'<tr><td>{company} · {loc}</td></tr>'
            f'<tr><td><a href="https://www.linkedin.com/comm/jobs/view/{i}/?trk=x">View job</a></td></tr></table>')


LI = ("<html><body><p>Your job alert for Software Intern in Canada</p>"
      + job(3900000001, "Software Engineer Intern (Summer 2027)", "Acme Robotics", "Waterloo, ON")
      + job(3900000002, "Machine Learning Co-op", "Northwind AI", "Vancouver, British Columbia, Canada")
      + job(3900000003, "Software Engineer Intern", "Contoso Inc", "Seattle, WA")
      + job(3900000004, "Senior Software Engineer", "Fabrikam", "Toronto, ON")
      + '<p><a href="https://www.linkedin.com/comm/jobs/search?origin=JOB_ALERT_EMAIL">See all jobs</a></p></body></html>')
eml("linkedin_alert", "LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>", "3 new jobs for software intern", html=LI, dkim="linkedin.com")
eml("linkedin_spoofed", "LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>", "3 new jobs for software intern", html=LI, dkim=None)
eml("linkedin_no_authres", "LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>", "jobs", html=LI, authres=False)
eml("workday_code", "Acme Careers <acme@myworkday.com>", "Your Workday verification code",
    html="<html><body><p>Hello,</p><p>Your verification code is: <b>482 913</b></p><p>It expires in 10 minutes.</p></body></html>", dkim="myworkday.com")
eml("greenhouse_link", "Greenhouse <no-reply@us.greenhouse-mail.io>", "Confirm your email address",
    html='<html><body><p>Please confirm your email.</p><a href="https://my.greenhouse.io/users/confirm?token=abc123">Confirm email</a>'
         '<a href="https://evil.example/confirm?t=1">Confirm (backup)</a><a href="http://my.greenhouse.io/x/confirm">insecure</a></body></html>',
    dkim="greenhouse-mail.io")
eml("marketing", "Deals <news@shop.example>", "Big sale, verify your savings code SAVE20",
    html='<html><body>Your code is 123456 <a href="https://shop.example/verify">verify</a></body></html>', dkim="shop.example")
eml("ats_marketing", "Lever <jobs@hire.lever.co>", "New roles you may like",
    html='<html><body>Check out openings <a href="https://jobs.lever.co/x">here</a></body></html>', dkim="hire.lever.co")
