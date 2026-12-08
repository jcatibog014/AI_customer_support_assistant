"""The desk a page is about.

There is one real desk, made by `flask --app penpal create-owner`. Every Try
Demo makes its own desk, so a visitor's changes never reach the real one.
Every query starts from a desk, and a row from another desk gives 404.
"""
from flask import abort
from sqlalchemy import select

from .models import Desk

MAIN_DESK_NAME = "Customer Support"


def main_desk(s):
    """The real desk (the oldest one that isn't a demo), or None before it is made."""
    return s.scalar(select(Desk).where(Desk.is_demo.is_(False)).order_by(Desk.id).limit(1))


def create_desk(s, name=MAIN_DESK_NAME, **fields):
    desk = Desk(name=name, **fields)
    s.add(desk)
    s.flush()
    return desk


def get_in_desk(s, model, row_id, desk):
    """A row by id, but only from this desk: anything else is "not found"."""
    row = s.get(model, row_id) if isinstance(row_id, int) else None
    if row is None or desk is None or row.desk_id != desk.id:
        abort(404)
    return row
