"""Shared Flask extension instances.

Kept in their own module so models and blueprints can import them without
creating circular imports.
"""

from __future__ import annotations

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """SQLAlchemy 2.x declarative base for typed models."""


db = SQLAlchemy(model_class=Base)
