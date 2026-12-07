"""Temporary SQLite and synthetic images for backend lifecycle tests."""
import copy
from pathlib import Path
import sqlite3
from unittest.mock import patch

from backend import database as db
from backend.inspection.repository import InspectionRepository
from backend.inspection.resources import InspectionResourceLoader
from tests.inspection_fixtures import GID, UID, ResourceFixture


class RuntimeFixture:
    def __init__(self, root, *, migrate=True):
        self.root = Path(root)
        self.path = self.root / 'isolated.db'
        self.resources = ResourceFixture(self.root)
        with patch.object(db, 'get_connection', self.connect):
            db.init_db()
        with self.connect() as c:
            for uid in (UID, UID + 1):
                c.execute('''INSERT INTO users(id,username,password_hash,remaining_credits,plan,status,is_admin,created_at,updated_at)
                    VALUES(?,?,?,20,'trial','active',0,?,?)''', (uid, 'synthetic-' + str(uid), 'not-a-password', db.utc_now_text(), db.utc_now_text()))
        self.repo = InspectionRepository(self.path)
        if migrate:
            self.repo.initialize('local')

    def connect(self):
        class Closing(sqlite3.Connection):
            def __exit__(self, *args):
                try:
                    return super().__exit__(*args)
                finally:
                    self.close()
        c = sqlite3.connect(self.path, factory=Closing, timeout=.2)
        c.row_factory = sqlite3.Row
        return c

    def insert(self, gid=GID, *, context=True):
        generation = self.resources.record['generation']
        with self.connect() as c:
            c.execute('''INSERT INTO generations(generation_id,user_id,created_at,status,image_1_key,image_2_key,image_3_key,image_4_key)
                VALUES(?,? ,?,'success',?,?,?,?)''', (gid, UID, db.utc_now_text(),
                    *(generation[f'image_{i}_key'].replace(GID, gid) for i in range(1, 5))))
            if context:
                row = copy.deepcopy(self.resources.record['context'])
                row.update(generation_id=gid, stage_id=gid, created_at=db.utc_now_text(), updated_at=db.utc_now_text())
                for role in ('front', 'back'):
                    if row.get(role + '_object_key'):
                        row[role + '_object_key'] = row[role + '_object_key'].replace(GID, gid)
                c.execute('INSERT INTO generation_contexts(' + ','.join(row) + ') VALUES(' + ','.join('?' for _ in row) + ')', tuple(row.values()))
        return gid

    def execute(self, sql, values=()):
        with self.connect() as c:
            return c.execute(sql, values).rowcount

    def rows(self, sql, values=()):
        with self.connect() as c:
            return [dict(row) for row in c.execute(sql, values)]

    def job(self, gid=GID):
        rows = self.rows('SELECT * FROM inspection_jobs WHERE generation_id=?', (gid,))
        return rows[0] if rows else None

    def loader(self):
        return InspectionResourceLoader(self.repo.lookup, generated_backend='local',
            generated_root=self.resources.root, tos_reader=self.resources.tos)
