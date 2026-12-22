"""Immich schema validation.

Validates that the Immich database schema contains all tables and columns
this sidecar depends on. Run on startup and before each sync cycle to detect
breaking schema changes from Immich upgrades.
"""

import logging
from uuid import UUID

import asyncpg

from src.db import acquire

logger = logging.getLogger(__name__)

REQUIRED_SCHEMA: dict[str, set[str]] = {
    "asset": {
        "id", "ownerId", "type", "originalPath",
        "fileCreatedAt", "fileModifiedAt", "isFavorite", "duration",
        "checksum", "checksumAlgorithm", "livePhotoVideoId", "originalFileName",
        "thumbhash", "isOffline", "libraryId", "isExternal", "localDateTime",
        "stackId", "duplicateId", "status", "visibility", "width", "height",
        "isEdited", "deletedAt",
    },
    "asset_exif": {
        "assetId", "dateTimeOriginal",
    },
    "asset_file": {
        "id", "assetId", "type", "path", "isEdited", "isProgressive",
    },
    "asset_edit": {
        "assetId", "action", "parameters", "sequence",
    },
    "asset_job_status": {
        "assetId", "facesRecognizedAt", "metadataExtractedAt",
        "duplicatesDetectedAt", "ocrAt",
    },
    "smart_search": {
        "assetId", "embedding",
    },
    "asset_ocr": {
        "assetId", "x1", "y1", "x2", "y2", "x3", "y3", "x4", "y4",
        "boxScore", "textScore", "text", "isVisible",
    },
    "ocr_search": {
        "assetId", "text",
    },
    "asset_video": {
        "assetId", "bitrate", "frameCount", "timeBase", "timeBaseNum",
        "isFragmented", "index", "profile",
        "level", "colorPrimaries", "colorTransfer", "colorMatrix", "dvProfile",
        "dvLevel", "dvBlSignalCompatibilityId", "codecName", "formatName",
        "formatLongName", "pixelFormat",
    },
    "asset_audio": {
        "assetId", "bitrate", "index", "profile", "codecName",
    },
    "asset_keyframe": {
        "assetId", "pts", "accDuration", "ownDuration", "totalDuration",
        "packetCount", "outputFrames",
    },
    "asset_face": {
        "id", "assetId", "personGroupId", "imageWidth", "imageHeight",
        "boundingBoxX1", "boundingBoxY1", "boundingBoxX2", "boundingBoxY2",
        "sourceType", "deletedAt", "updatedAt", "isVisible",
    },
    "face_search": {
        "faceId", "embedding",
    },
    "person": {
        "ownerId", "personGroupId", "name", "thumbnailPath", "isHidden",
        "birthDate", "faceAssetId", "isFavorite", "color",
    },
    "person_group": {
        "id", "clusterGroupId",
    },
    "cluster_group": {
        "id",
    },
    "album": {
        "id", "updatedAt", "deletedAt",
    },
    "album_user": {
        "albumId", "userId", "role",
    },
    "album_asset": {
        "albumId", "assetId",
    },
    "library": {
        "id", "ownerId", "deletedAt",
    },
    "user": {
        "id", "deletedAt", "clusterGroupId",
    },
}


class SchemaValidationError(RuntimeError):
    """Raised when the Immich database schema doesn't match expectations."""


# Columns the sidecar supplies when INSERTing into each Immich table.
# Used to detect new NOT NULL columns (without defaults) that would cause
# INSERT failures after an Immich upgrade.
INSERTED_COLUMNS: dict[str, set[str]] = {
    "asset": {
        "id", "ownerId", "type", "originalPath",
        "fileCreatedAt", "fileModifiedAt", "isFavorite", "duration",
        "checksum", "checksumAlgorithm", "livePhotoVideoId", "originalFileName",
        "thumbhash", "isOffline", "libraryId", "isExternal", "localDateTime",
        "stackId", "duplicateId", "status", "visibility", "width", "height",
    },
    "asset_exif": {
        "assetId", "make", "model", "exifImageWidth", "exifImageHeight",
        "fileSizeInByte", "orientation", "dateTimeOriginal", "modifyDate",
        "lensModel", "fNumber", "focalLength", "iso", "latitude", "longitude",
        "city", "state", "country", "description", "fps", "exposureTime",
        "livePhotoCID", "timeZone", "projectionType", "profileDescription",
        "colorspace", "bitsPerSample", "autoStackId", "rating", "tags",
        "lockedProperties",
    },
    "asset_file": {
        "id", "assetId", "type", "path", "isEdited", "isProgressive",
    },
    "asset_edit": {
        "assetId", "action", "parameters", "sequence",
    },
    "asset_job_status": {
        "assetId", "facesRecognizedAt", "metadataExtractedAt",
        "duplicatesDetectedAt", "ocrAt",
    },
    "smart_search": {
        "assetId", "embedding",
    },
    "asset_ocr": {
        "assetId", "x1", "y1", "x2", "y2", "x3", "y3", "x4", "y4",
        "boxScore", "textScore", "text", "isVisible",
    },
    "ocr_search": {
        "assetId", "text",
    },
    "asset_video": {
        "assetId", "bitrate", "frameCount", "timeBase", "timeBaseNum",
        "isFragmented", "index", "profile",
        "level", "colorPrimaries", "colorTransfer", "colorMatrix", "dvProfile",
        "dvLevel", "dvBlSignalCompatibilityId", "codecName", "formatName",
        "formatLongName", "pixelFormat",
    },
    "asset_audio": {
        "assetId", "bitrate", "index", "profile", "codecName",
    },
    "asset_keyframe": {
        "assetId", "pts", "accDuration", "ownDuration", "totalDuration",
        "packetCount", "outputFrames",
    },
    "asset_face": {
        "id", "assetId", "personGroupId", "imageWidth", "imageHeight",
        "boundingBoxX1", "boundingBoxY1", "boundingBoxX2", "boundingBoxY2",
        "sourceType", "isVisible",
    },
    # face_search is deliberately absent. Since schema v4 the sidecar never
    # inserts into it -- copies get no embedding at all -- so a new NOT NULL
    # column there is Immich's business, not ours. Declaring it here would
    # refuse to start the sidecar over a table it only ever deletes from.
    "person": {
        "ownerId", "personGroupId", "name", "thumbnailPath", "isHidden",
        "birthDate", "isFavorite", "color",
    },
    "album_asset": {
        "albumId", "assetId",
    },
}

# NOT NULL columns Immich fills itself, from a BEFORE INSERT trigger, so the
# sidecar must leave them out of its INSERTs. table -> (trigger, columns).
# Since v3.3.5 asset_face carries a denormalized copy of its asset's owner and
# visibility, which asset_face_set_asset_state copies from the asset row on
# every insert (overwriting anything supplied) and asset_face_update_asset_state
# keeps in step afterwards. Like asset.isEdited, it is derived, not ours to set.
# The columns only count as supplied while the trigger exists: without it they
# really are unsupplied, and every face INSERT would fail.
TRIGGER_SUPPLIED_COLUMNS: dict[str, tuple[str, set[str]]] = {
    "asset_face": ("asset_face_set_asset_state", {"ownerId", "assetVisibility"}),
}

# Child tables that must CASCADE DELETE from asset.id.
# cleanup.py deletes from asset and relies on cascades for these.
EXPECTED_CASCADE_CHILDREN: set[str] = {
    "asset_exif", "asset_file", "asset_face", "smart_search", "asset_job_status",
    "asset_ocr", "ocr_search", "asset_video", "asset_audio", "asset_keyframe",
    "asset_edit",
}

# Unique/PK constraints required for ON CONFLICT clauses on Immich tables.
# Each entry is table -> frozenset of column names that must be covered by
# a single unique or primary key constraint.
EXPECTED_UNIQUE_CONSTRAINTS: dict[str, list[frozenset[str]]] = {
    # Likewise no face_search: its ON CONFLICT went with the embedding copy.
    "album_asset": [frozenset({"albumId", "assetId"})],
    # person's composite PK, which ensure_target_person's ON CONFLICT targets.
    # New in v3.2.0 and the least settled of the three, so the one most worth
    # catching at startup rather than mid-sync.
    "person": [frozenset({"ownerId", "personGroupId"})],
}


async def validate_schema(conn: asyncpg.Connection | None = None) -> None:
    """Validate that all required Immich tables and columns exist.

    Queries information_schema.columns and compares against REQUIRED_SCHEMA.
    Also checks for new NOT NULL columns (without defaults) in tables the
    sidecar INSERTs into — these would cause hard failures at runtime.
    Raises SchemaValidationError listing every problem found.
    """
    expected_tables = list(REQUIRED_SCHEMA.keys())
    insert_tables = list(INSERTED_COLUMNS.keys())

    async def _check(c: asyncpg.Connection) -> None:
        rows = await c.fetch(
            """
            SELECT table_name, column_name
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = ANY($1)
            """,
            expected_tables,
        )

        # Build actual schema: table -> set of columns
        actual: dict[str, set[str]] = {}
        for row in rows:
            actual.setdefault(row["table_name"], set()).add(row["column_name"])

        missing_tables: list[str] = []
        missing_columns: dict[str, list[str]] = {}

        for table, expected_cols in REQUIRED_SCHEMA.items():
            if table not in actual:
                missing_tables.append(table)
                continue
            missing = expected_cols - actual[table]
            if missing:
                missing_columns[table] = sorted(missing)

        # Check for new NOT NULL columns without defaults that the sidecar
        # doesn't supply — these would cause every INSERT to fail.
        required_rows = await c.fetch(
            """
            SELECT table_name, column_name
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = ANY($1)
              AND is_nullable = 'NO'
              AND column_default IS NULL
              AND is_identity = 'NO'
              AND is_generated = 'NEVER'
            """,
            insert_tables,
        )
        # tgtype bit 1 is ROW, 2 is BEFORE, 4 is INSERT; tgenabled 'D' is
        # disabled. An AFTER or statement-level trigger runs too late to fill
        # a NOT NULL column, so only an enabled BEFORE INSERT row one counts.
        trigger_rows = await c.fetch(
            """
            SELECT cl.relname AS table_name, t.tgname AS trigger_name
            FROM pg_trigger t
            JOIN pg_class cl ON t.tgrelid = cl.oid
            JOIN pg_namespace n ON n.oid = cl.relnamespace
            WHERE n.nspname = 'public'
              AND NOT t.tgisinternal
              AND t.tgenabled <> 'D'
              AND t.tgtype & 7 = 7
            """,
        )
        insert_triggers = {(row["table_name"], row["trigger_name"]) for row in trigger_rows}
        trigger_supplied: dict[str, set[str]] = {
            table: cols
            for table, (trigger, cols) in TRIGGER_SUPPLIED_COLUMNS.items()
            if (table, trigger) in insert_triggers
        }

        unsupplied: dict[str, list[str]] = {}
        for row in required_rows:
            table = row["table_name"]
            col = row["column_name"]
            supplied = INSERTED_COLUMNS.get(table, set()) | trigger_supplied.get(table, set())
            if col not in supplied:
                unsupplied.setdefault(table, []).append(col)

        # Check CASCADE DELETE from asset to expected child tables.
        constraint_problems: list[str] = []
        cascade_rows = await c.fetch(
            """
            SELECT child.relname AS child_table
            FROM pg_constraint con
            JOIN pg_class child ON con.conrelid = child.oid
            JOIN pg_class parent ON con.confrelid = parent.oid
            JOIN pg_namespace n ON n.oid = parent.relnamespace
            WHERE parent.relname = 'asset'
              AND n.nspname = 'public'
              AND con.contype = 'f'
              AND con.confdeltype = 'c'
            """,
        )
        cascade_children = {row["child_table"] for row in cascade_rows}
        missing_cascades = EXPECTED_CASCADE_CHILDREN - cascade_children
        if missing_cascades:
            constraint_problems.append(
                f"Missing CASCADE DELETE from 'asset' to: "
                f"{', '.join(sorted(missing_cascades))}"
            )

        # Check unique/PK constraints needed for ON CONFLICT clauses.
        for table, required_constraints in EXPECTED_UNIQUE_CONSTRAINTS.items():
            if table in missing_tables:
                continue
            uc_rows = await c.fetch(
                """
                SELECT con.oid,
                       array_agg(a.attname ORDER BY array_position(con.conkey, a.attnum)) AS cols
                FROM pg_constraint con
                JOIN pg_class cl ON con.conrelid = cl.oid
                JOIN pg_namespace n ON n.oid = cl.relnamespace
                JOIN pg_attribute a ON a.attrelid = cl.oid AND a.attnum = ANY(con.conkey)
                WHERE cl.relname = $1
                  AND n.nspname = 'public'
                  AND con.contype IN ('p', 'u')
                GROUP BY con.oid
                """,
                table,
            )
            actual_constraints = [frozenset(row["cols"]) for row in uc_rows]
            for required in required_constraints:
                if required not in actual_constraints:
                    constraint_problems.append(
                        f"Missing unique constraint on '{table}' "
                        f"({', '.join(sorted(required))}) — ON CONFLICT will fail"
                    )

        if missing_tables or missing_columns or unsupplied or constraint_problems:
            parts = []
            if missing_tables:
                parts.append(f"Missing tables: {', '.join(sorted(missing_tables))}")
            for table, cols in sorted(missing_columns.items()):
                parts.append(f"Missing columns in '{table}': {', '.join(cols)}")
            for table, cols in sorted(unsupplied.items()):
                parts.append(
                    f"New required columns in '{table}' not supplied by sidecar: "
                    f"{', '.join(sorted(cols))} — INSERTs will fail"
                )
            for problem in constraint_problems:
                parts.append(problem)
            msg = (
                "Immich schema validation failed — the database schema does not match "
                "what this sidecar expects. This usually means Immich was upgraded to a "
                "version with breaking schema changes.\n" + "\n".join(parts)
            )
            raise SchemaValidationError(msg)

        logger.info("Schema validation passed (%d tables, %d columns checked)",
                     len(REQUIRED_SCHEMA),
                     sum(len(cols) for cols in REQUIRED_SCHEMA.values()))

    if conn is not None:
        await _check(conn)
    else:
        async with acquire() as c:
            await _check(c)


async def validate_cluster_group(conn: asyncpg.Connection, user_ids: list[UUID]) -> None:
    """Assert every user shares one cluster group.

    The sidecar copies ``asset_face."personGroupId"`` verbatim from source to
    target. A ``person_group`` belongs to exactly one ``cluster_group``, and
    Immich scopes face search and recognition by the acting user's
    ``clusterGroupId``. If the users are in different cluster groups the copied
    identity is invisible to the target and Immich's cleanup will eventually
    null the faces, so refuse to start.
    """
    rows = await conn.fetch(
        'SELECT id, "clusterGroupId" FROM "user" WHERE id = ANY($1) AND "deletedAt" IS NULL',
        list(user_ids),
    )
    found = {row["id"]: row["clusterGroupId"] for row in rows}

    missing = [str(uid) for uid in user_ids if uid not in found]
    if missing:
        raise SchemaValidationError(
            f"Configured user(s) not found in Immich: {', '.join(missing)}"
        )

    groups = set(found.values())
    if len(groups) > 1:
        detail = ", ".join(f"{uid}={found[uid]}" for uid in user_ids)
        raise SchemaValidationError(
            "All configured users must share one cluster group so face identity "
            f"can be copied between them. Found {len(groups)} groups: {detail}. "
            "Fix this in Immich under Account Settings > Sharing > Cluster group. "
            "Note that joining a group requires resetting facial recognition for "
            "every member, which discards existing names and birth dates."
        )
