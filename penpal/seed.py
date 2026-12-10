"""Try Demo: a private sample desk for each visitor, deleted after 24 hours.

The desk is the support team of **Habi Home**, a made-up online shop for woven
home goods (baskets, mats, throws). The visitor is Rina Cruz, a Team Lead, and
can play the other roles with View As. Everything in it is sample data,
marked Sample on the pages.

Each stage adds what its pages need: build() calls every function in
`fillers` with (s, desk, people, moment). The people, places and orders are
made up; none of them are real.
"""
from sqlalchemy import select
from werkzeug.security import generate_password_hash

from .models import ADMIN, AGENT, LEAD, User

SHOP_NAME = "Habi Home"
VISITOR_NAME = "Rina Cruz"

# One sample person per role; View As logs in as them.
PEOPLE = (
    (LEAD, "Rina Cruz", "rina@habihome.example"),
    (AGENT, "Paolo Reyes", "paolo@habihome.example"),
    (ADMIN, "Liza Manalo", "liza@habihome.example"),
)
VIEW_AS = {role: (name, email) for role, name, email in PEOPLE}

# Later stages append here: fill(s, desk, people, moment).
fillers = []
# And here: hook(app, desk_id), called after the new demo desk is committed, for slow sample work
# (the eval suite's sample runs) that goes on in the background while the visitor looks around.
after_build = []

# Sample people never log in with a password, but the column can't be empty.
# One hash for all of them, made once (hashing is slow on purpose).
_NO_PASSWORD = None


def _no_password():
    global _NO_PASSWORD
    if _NO_PASSWORD is None:
        import secrets
        _NO_PASSWORD = generate_password_hash(secrets.token_urlsafe(24))
    return _NO_PASSWORD


def build(s, moment, expires_at):
    """Make a demo desk with its people and every stage's sample data. The caller commits."""
    from .desks import create_desk
    desk = create_desk(s, name=SHOP_NAME, is_demo=True, demo_expires_at=expires_at, created_at=moment)
    people = {}
    for role, name, email in PEOPLE:
        user = User(desk_id=desk.id, name=name, email=email, role=role, password_hash=_no_password(),
                    created_at=moment)
        user.desk = desk
        s.add(user)
        people[role] = user
    s.flush()
    for fill in fillers:
        fill(s, desk, people, moment)
    return desk


def view_as_user(s, desk, role):
    """The sample person who plays this role in this demo desk."""
    name, email = VIEW_AS[role]
    return s.scalar(select(User).where(User.desk_id == desk.id, User.email == email))
