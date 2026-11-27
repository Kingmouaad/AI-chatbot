"""Session check for the API: who may call it. Fake request and database, no Neon needed."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.auth import current_member


class FakeDB:
    def __init__(self, row):
        self.row, self.token = row, None

    def execute(self, _stmt, params):
        self.token = params["token"]
        return SimpleNamespace(first=lambda: self.row)


def call(cookies, row):
    db = FakeDB(row)
    return current_member(SimpleNamespace(cookies=cookies), db), db


@pytest.mark.parametrize(
    "cookies, row, status",
    [
        ({}, None, 401),  # not signed in
        ({"better-auth.session_token": "stale.sig"}, None, 401),  # unknown or expired session
        ({"better-auth.session_token": "tok.sig"}, SimpleNamespace(id="u", role="outsider"), 403),
        ({"better-auth.session_token": "tok.sig"}, SimpleNamespace(id="u", role=None), 403),
    ],
)
def test_refused(cookies, row, status):
    with pytest.raises(HTTPException) as caught:
        call(cookies, row)
    assert caught.value.status_code == status


@pytest.mark.parametrize("role", ["student", "teacher", "worker"])
@pytest.mark.parametrize("name", ["better-auth.session_token", "__Secure-better-auth.session_token"])
def test_members_get_in_and_only_the_token_is_looked_up(role, name):
    user, db = call({name: "abc123.c2lnbmF0dXJl%3D"}, SimpleNamespace(id="u", role=role))
    assert user.role == role and db.token == "abc123"
