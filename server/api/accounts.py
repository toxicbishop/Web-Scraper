"""The environment login owns the original workspace. Member IDs never depend on names."""
import os
import re
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from api.auth import hash_password, verify_configured_credentials, verify_password
from models import db as database
from models.db import Account, PRIMARY


@dataclass(frozen=True)
class Identity:
    owner: str
    username: str
    version: int = 1

    @property
    def admin(self):
        return self.owner == PRIMARY


def primary_name():
    return os.getenv("AUTH_USERNAME", "").strip()


def authenticate(username, password):
    try:
        if verify_configured_credentials(username, password):
            return Identity(PRIMARY, username)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if username != primary_name():
        with database.SessionLocal() as db:
            member = db.query(Account).filter_by(username=username, enabled=True).first()
            if member and verify_password(password, member.password_hash):
                return Identity(member.id, member.username, member.session_version)
    raise HTTPException(status_code=401, detail="Invalid credentials")


def from_claims(claims):
    owner = claims.get("owner", PRIMARY)
    name = claims["sub"]
    if owner == PRIMARY:
        if name == primary_name() and name:
            return Identity(PRIMARY, name)
    elif isinstance(owner, str):
        with database.SessionLocal() as db:
            member = db.get(Account, owner)
            if (member and member.enabled and member.username == name and name != primary_name()
                    and member.session_version == claims.get("version")):
                return Identity(owner, name, member.session_version)
    raise HTTPException(status_code=401, detail="Account or session is inactive")


def public_account(member):
    return {"id": member.id, "username": member.username, "enabled": member.enabled,
            "created_at": member.created_at}


def provision(db, username, password):
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,79}", username):
        raise HTTPException(status_code=400, detail="Use a username of up to 80 letters, numbers, dots, underscores or hyphens.")
    if not 12 <= len(password) <= 512 or not password.strip():
        raise HTTPException(status_code=400, detail="Use a password of 12 to 512 characters.")
    conflict = HTTPException(status_code=409, detail="That username is already in use.")
    if username.casefold() == primary_name().casefold():
        raise conflict
    member = Account(username=username, password_hash=hash_password(password))
    db.add(member)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise conflict from exc
    return public_account(member)
