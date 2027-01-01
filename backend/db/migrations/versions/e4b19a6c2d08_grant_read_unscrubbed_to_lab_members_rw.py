"""Issue sample:read_unscrubbed to read-write lab members.

Maintainer decision, 2026-12-31: Lab Collaborators and Bioinformatics Users may
read a sample's pre-scrub reads, as Lab Leads already may. Scrubbing is a
pipeline a person launches, so these are the people who hold the uploaded reads
before anyone has.

``PRESET_GRANTS`` is a template, not a live view: a verb added to a preset
reaches nobody on an existing deployment until something issues the rows. This
does, for the two ``permission_groups`` that map to ``lab_member_rw``, at each
member's own lab.

The group names and the verb are literals, not reads of ``MEMBERSHIP_PRESETS``
or ``PRESET_GRANTS``: a migration must write the rows in five years that it
writes today. Only ``lab_scope_sql`` is imported, the sanctioned SQL form of the
lab scope path (Critical Rule 73).

Lab Leads were issued this verb by ``b2f47c1a9e30``. The downgrade removes only
the rows this migration could have written, matched by membership, so a Lab
Lead keeps theirs.

Revision ID: e4b19a6c2d08
Revises: c3a8e2b61f47
Create Date: 2026-12-31
"""

import logging
from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

from backend.authz.scope import lab_scope_sql

revision: str = "e4b19a6c2d08"  # pragma: allowlist secret
down_revision: str | None = "c3a8e2b61f47"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")

# Critical Rule 1: sacred permission_groups values. Both map to lab_member_rw.
_GROUPS = ["Lab Collaborator", "Bioinformatics User"]
_CAPABILITY = "sample:read_unscrubbed"
# Must match backend.authz.reseed.GRANT_SOURCE, so a later membership sync owns
# these rows. Written out so the migration does not import reseed.
_SOURCE = "reseed"

# The members this migration speaks for, as (principal, scope).
_MEMBERS = (
    f"SELECT lm.user_id::text AS principal_id, {lab_scope_sql(labs='l')} AS scope_ref "
    "FROM lab_membership lm "
    "JOIN permission_groups pg ON pg.id = lm.permission_group_id "
    "JOIN labs l ON l.id = lm.lab_id "
    "WHERE pg.name = ANY(:groups)"
)
_PARAMS = {"capability": _CAPABILITY, "source": _SOURCE, "groups": _GROUPS}


def issue_grants(conn) -> int:
    """The upgrade body, taking its connection so a test can run it in a savepoint.

    A database built from empty already holds these rows, because an earlier
    migration reseeds from the live preset; only an existing deployment can show
    that this does anything. Returns the rows inserted.
    """
    inserted = conn.execute(
        text(
            "INSERT INTO authz_capability_grants "
            "  (principal_id, capability, scope_ref, source, not_after) "
            f"SELECT m.principal_id, :capability, m.scope_ref, :source, NULL FROM ({_MEMBERS}) m "
            "ON CONFLICT DO NOTHING"
        ),
        _PARAMS,
    ).rowcount
    logger.info("%s: %d grants issued to %r members", _CAPABILITY, inserted, _GROUPS)
    return inserted


def revoke_grants(conn) -> int:
    """The downgrade body: the same members' rows, and no Lab Lead's.

    ``lab_membership`` holds one group per user and lab, so a Lab Director's
    row at a lab is never one of these.
    """
    return conn.execute(
        text(
            "DELETE FROM authz_capability_grants g "
            "WHERE g.capability = :capability AND g.source = :source "
            f"AND (g.principal_id, g.scope_ref) IN (SELECT m.principal_id, m.scope_ref FROM ({_MEMBERS}) m) "
        ),
        _PARAMS,
    ).rowcount


def upgrade() -> None:
    issue_grants(op.get_bind())


def downgrade() -> None:
    revoke_grants(op.get_bind())
