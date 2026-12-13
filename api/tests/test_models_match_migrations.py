"""The models and the migrations describe the same schema (the same check CI runs with alembic check)."""

from alembic import command
from alembic.config import Config

from tests.conftest import API_DIR


def test_models_match_the_migrated_database(database):
    command.check(Config(str(API_DIR / "alembic.ini")))
