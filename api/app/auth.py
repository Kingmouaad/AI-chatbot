from fastapi import Depends, HTTPException, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import get_db

# Who may use the API: people belonging to the university. Outsiders are signed in but refused.
MEMBER_ROLES = {"student", "teacher", "worker"}
# Better Auth's session cookie; the __Secure- prefix is what it uses over https (Vercel).
COOKIES = ("__Secure-better-auth.session_token", "better-auth.session_token")


def current_member(request: Request, db: Session = Depends(get_db)):
    """The signed-in Better Auth user (id, role), read straight from the shared Neon tables.
    401 without a live session, 403 when the user isn't a student, teacher or university worker."""
    cookie = next((request.cookies[name] for name in COOKIES if name in request.cookies), None)
    if not cookie:
        raise HTTPException(status_code=401, detail="not signed in")
    # The cookie is "<token>.<signature>". The token is a random secret stored in the session
    # table, so finding a live row for it is the proof; the signature isn't needed on top.
    # ponytail: no per-request cache, one indexed lookup per call; cache if it shows in latency.
    user = db.execute(
        text(
            'SELECT u.id, u.role FROM session s JOIN "user" u ON u.id = s."userId" '
            'WHERE s.token = :token AND s."expiresAt" > now()'
        ),
        {"token": cookie.split(".", 1)[0]},
    ).first()
    if user is None:
        raise HTTPException(status_code=401, detail="session expired")
    if user.role not in MEMBER_ROLES:
        raise HTTPException(status_code=403, detail="only students, teachers and university staff")
    return user
