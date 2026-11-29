"""What a backup says about itself (ADR 0031).

A backup is a folder holding one file per table and a manifest. The manifest is written last, so
a folder without one is an unfinished backup and is never offered for a restore.
"""

from pydantic import Field

from fantasy_helper.domain._base import DomainModel, UtcDatetime

FORMAT_VERSION = 1


class BackupTable(DomainModel):
    """One table's file: how many rows it holds and two checksums.

    `sha256` is of the stored (gzipped) bytes, so a damaged upload is caught without unpacking it.
    `content_sha256` is of the JSON lines themselves, which depend only on the data, so a restored
    database can be exported again and compared with the manifest, byte for byte."""

    name: str
    file: str
    rows: int = Field(ge=0)
    stored_bytes: int = Field(ge=0)
    sha256: str
    content_sha256: str


class BackupManifest(DomainModel):
    format_version: int
    created_at: UtcDatetime
    app_version: str
    # The database's migration revision when it was read. A backup restores only into a database
    # at the same revision (the files hold exactly that revision's columns).
    revision: str
    tables: tuple[BackupTable, ...]

    @property
    def total_rows(self) -> int:
        return sum(t.rows for t in self.tables)

    @property
    def total_bytes(self) -> int:
        return sum(t.stored_bytes for t in self.tables)
