from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from itertools import zip_longest
from functools import wraps
from pathlib import Path
from typing import Any

from ..db import Database, utc_now
from .sample_numbers import (
    OLD_STANDARDS, SampleQueueError, normalize_name, read_sample_numbers, write_sample_numbers, _parse_lines, _resolve_sam,
)


def _queue_mutation(operation):
    @wraps(operation)
    def guarded(*args, **kwargs):
        try:
            return operation(*args, **kwargs)
        except sqlite3.IntegrityError as exc:
            if "queue item in use" not in str(exc):
                raise
            raise SampleQueueError(
                "queue_item_in_use", "队列项已关联采集，不能删除或修改采前参数", status_code=409
            ) from exc

    return guarded


class SampleQueueService:
    def current_queue(self) -> dict[str, Any] | None:
        with self.database.read() as db:
            row = db.execute('SELECT queue_id FROM sample_queue_runtime_state WHERE id=1').fetchone()
        return self.get(row['queue_id']) if row and row['queue_id'] is not None else None

    def select_queue(self, queue_id: int | None, actor_user_id: int) -> dict[str, Any] | None:
        queue = self.get(queue_id) if queue_id is not None else None
        with self.database.write() as db:
            db.execute('INSERT INTO sample_queue_runtime_state VALUES (1,?,?) ON CONFLICT(id) '
                       'DO UPDATE SET queue_id=excluded.queue_id, updated_at=excluded.updated_at',
                       (queue_id, utc_now()))
            db.execute("INSERT INTO audit_events(actor_user_id,action,target_type,target_id,details_json,created_at) "
                       "VALUES (?, 'sample_queue.select', 'sample_queue', ?, '{}', ?)",
                       (actor_user_id, queue_id, utc_now()))
        return queue

    def __init__(self, database: Database, *, name_locked: Callable[[sqlite3.Connection, int], bool] | None = None):
        self.database = database
        self._name_locked = name_locked

    def _items(self, db, queue_id: int) -> list[dict[str, Any]]:
        rows = db.execute("SELECT * FROM sample_queue_items WHERE queue_id=? ORDER BY position", (queue_id,)).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def pending(item) -> bool:
        # 旧表按谱带展开时 0 次占一格，但预录采集跳过它，不能自动激发。
        return not item["spectrum_hash"] and item["repeats"] > 0

    @staticmethod
    def capture_rows(connection: sqlite3.Connection, queue_ids: set[int]) -> dict[int, dict[str, Any]]:
        """Read effective sample numbers in queue order within the caller's snapshot."""
        queues = {}
        if queue_ids:
            rows = connection.execute(
                f"""SELECT q.id AS queue_id, q.name, i.id, i.repeats, i.spectrum_hash,
                           COALESCE(NULLIF(i.post_name, ''), i.pre_name, '') AS sample_name
                    FROM sample_queues q
                    LEFT JOIN sample_queue_items i ON i.queue_id=q.id AND i.repeats>0
                    WHERE q.id IN ({','.join('?' for _ in queue_ids)}) ORDER BY q.id, i.position""",
                tuple(queue_ids))
            for row in rows:
                queue = queues.setdefault(row['queue_id'], {'name': row['name'], 'items': {}})
                if row['id'] is not None:
                    queue['items'][row['id']] = row
        return queues

    @staticmethod
    def matching_queue_ids(connection: sqlite3.Connection, search: str) -> list[int]:
        """A grouped search also finds a queue by its name or a not-yet-captured number."""
        return [row[0] for row in connection.execute(
            """SELECT id FROM sample_queues WHERE instr(lower(name), lower(?)) > 0
               UNION SELECT queue_id FROM sample_queue_items WHERE repeats>0 AND
                    instr(lower(COALESCE(NULLIF(post_name, ''),pre_name)), lower(?)) > 0""",
            (search, search))]

    @classmethod
    def _status(cls, items, previous: str) -> str:
        acquired = any(item["spectrum_hash"] for item in items)
        if not any(cls.pending(item) for item in items):
            return "completed" if acquired else "draft"
        return "ready" if acquired or previous != "draft" else "draft"

    @classmethod
    def _refresh_status(cls, db, queue_id: int, now: str) -> str:
        previous = db.execute("SELECT status FROM sample_queues WHERE id=?", (queue_id,)).fetchone()[0]
        items = db.execute("SELECT spectrum_hash, repeats FROM sample_queue_items WHERE queue_id=?", (queue_id,)).fetchall()
        status = cls._status(items, previous)
        db.execute("UPDATE sample_queues SET status=?, updated_at=? WHERE id=?", (status, now, queue_id))
        return status

    def get(self, queue_id: int) -> dict[str, Any]:
        with self.database.read() as db:
            queue = db.execute("SELECT * FROM sample_queues WHERE id=?", (queue_id,)).fetchone()
            if not queue:
                raise SampleQueueError("queue_not_found", "队列不存在", status_code=404)
            result = dict(queue)
            option = db.execute("SELECT name_length FROM sample_queue_options WHERE queue_id=?", (queue_id,)).fetchone()
            result["name_length"] = int(option[0]) if option else 10
            result["items"] = self._items(db, queue_id)
            result["status"] = self._status(result["items"], result["status"])
            result["record_count"] = len(result["items"])
            result["expanded_bands"] = sum(item["expanded_bands"] for item in result["items"])
            return result

    def get_item(self, queue_id: int, item_id: int, *, connection: sqlite3.Connection | None = None) -> dict[str, Any]:
        """Public application-service lookup used by acquisition workflows."""

        if connection is None:
            with self.database.read() as db:
                return self.get_item(queue_id, item_id, connection=db)
        row = connection.execute(
            "SELECT * FROM sample_queue_items WHERE id=? AND queue_id=?", (item_id, queue_id)
        ).fetchone()
        if row is None:
            raise SampleQueueError("queue_item_not_found", "队列项不存在", status_code=404)
        return dict(row)

    def list(self) -> list[dict[str, Any]]:
        with self.database.read() as db:
            ids = [row[0] for row in db.execute("SELECT id FROM sample_queues ORDER BY updated_at DESC").fetchall()]
        return [self.get(queue_id) for queue_id in ids]

    def create(
        self, name: str, items: list[dict[str, Any]], actor: int | None, source_sha256: str | None = None,
        *, name_length: int | None = None
    ) -> dict[str, Any]:
        now = utc_now()
        normalized_items = self._validate_items(items, name_length or 10)
        with self.database.write() as db:
            queue_id = self._insert_queue(db, name, normalized_items, actor, source_sha256, name_length or 10, now)
        return self.get(queue_id)

    def _insert_queue(self, db, name, items, actor, fingerprint, name_length, now):
        cur = db.execute(
            "INSERT INTO sample_queues(name, source_sha256, created_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (name.strip() or "未命名队列", fingerprint, actor, now, now),
        )
        queue_id = int(cur.lastrowid)
        db.execute("INSERT INTO sample_queue_options VALUES (?,?)", (queue_id, name_length))
        self._replace_items(db, queue_id, items, now)
        self._audit(db, actor, "sample_queue.create", queue_id, {"record_count": len(items)})
        return queue_id

    @_queue_mutation
    def update(
        self, queue_id: int, items: list[dict[str, Any]], actor: int | None, *, name_length: int | None = None
    ) -> dict[str, Any]:
        now = utc_now()
        with self.database.write() as db:
            if not db.execute("SELECT 1 FROM sample_queues WHERE id=?", (queue_id,)).fetchone():
                raise SampleQueueError("queue_not_found", "队列不存在", status_code=404)
            option = db.execute("SELECT name_length FROM sample_queue_options WHERE queue_id=?", (queue_id,)).fetchone()
            limit = name_length or (int(option[0]) if option else 10)
            normalized_items = self._validate_items(items, limit)
            for row in db.execute("SELECT post_name FROM sample_queue_items WHERE queue_id=?", (queue_id,)):
                if row[0]:
                    normalize_name(row[0], limit)
            db.execute(
                "INSERT INTO sample_queue_options VALUES (?,?) ON CONFLICT(queue_id) DO UPDATE SET name_length=excluded.name_length",
                (queue_id, limit),
            )
            self._replace_items(db, queue_id, normalized_items, now)
            self._refresh_status(db, queue_id, now)
            self._audit(db, actor, "sample_queue.update", queue_id, {"record_count": len(normalized_items)})
        return self.get(queue_id)

    def rename(self, queue_id: int, item_id: int, post_name: str, actor: int | None) -> dict[str, Any]:
        name, _ = normalize_name(post_name, self.get(queue_id)["name_length"])
        if not name:
            raise SampleQueueError("sample_name_invalid", "采集后名称不能为空")
        now = utc_now()
        with self.database.write() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self.get_item(queue_id, item_id, connection=db)
            if self._name_locked is None:
                raise SampleQueueError("queue_usage_unavailable", "未配置摄谱任务占用检查，不能修改队列样号", status_code=409)
            if self._name_locked(db, item_id):
                raise SampleQueueError("queue_item_in_use", "样号已关联摄谱任务，请在采集完成后从样品摄谱中改名",
                                       status_code=409)
            db.execute("UPDATE sample_queue_items SET post_name=?, updated_at=? WHERE id=?", (name, now, item_id))
            db.execute("UPDATE sample_queues SET updated_at=? WHERE id=?", (now, queue_id))
            self._audit(
                db,
                actor,
                "sample_queue.rename",
                item_id,
                {
                    "queue_id": queue_id,
                    "from": row["post_name"] or row["pre_name"],
                    "to": name,
                    "spectrum_hash": row["spectrum_hash"],
                },
            )
        return self.get(queue_id)

    def rename_linked_item(
        self,
        queue_id: int,
        item_id: int,
        post_name: str,
        actor: int | None,
        *,
        connection: sqlite3.Connection,
        name_length: int | None = None,
    ) -> str:
        """Rename a queue item inside a caller-owned acquisition transaction."""

        option = connection.execute("SELECT name_length FROM sample_queue_options WHERE queue_id=?", (queue_id,)).fetchone()
        limit = name_length or (int(option[0]) if option else 10)
        name, _ = normalize_name(post_name, limit)
        # 缩短长度时检查队列所有名称，不能截断其他已录入样号。
        # 切换长度模式前核对队列全部现有名称，不能只让被改名的一项满足新限制。
        for item in connection.execute("SELECT pre_name,post_name FROM sample_queue_items WHERE queue_id=?", (queue_id,)):
            normalize_name(item[0], limit)
            if item[1]:
                normalize_name(item[1], limit)
        connection.execute(
            "INSERT INTO sample_queue_options VALUES (?,?) ON CONFLICT(queue_id) DO UPDATE SET name_length=excluded.name_length",
            (queue_id, limit),
        )
        if not name:
            raise SampleQueueError("sample_name_invalid", "采集后名称不能为空")
        row = connection.execute(
            "SELECT * FROM sample_queue_items WHERE id=? AND queue_id=?",
            (item_id, queue_id),
        ).fetchone()
        if row is None:
            raise SampleQueueError("queue_item_not_found", "队列项不存在", status_code=404)
        now = utc_now()
        # 使用采集调用方连接更新后命名和审计；这里不自行提交，保证采集改名能一起回滚。
        connection.execute(
            "UPDATE sample_queue_items SET post_name=?, updated_at=? WHERE id=?",
            (name, now, item_id),
        )
        connection.execute("UPDATE sample_queues SET updated_at=? WHERE id=?", (now, queue_id))
        self._audit(
            connection,
            actor,
            "sample_queue.rename",
            item_id,
            {
                "queue_id": queue_id,
                "from": row["post_name"] or row["pre_name"],
                "to": name,
                "spectrum_hash": row["spectrum_hash"],
            },
        )
        return name

    def attach_acquisition(
        self,
        queue_id: int,
        item_id: int,
        spectrum_hash: str,
        actor: int | None,
        *,
        connection: sqlite3.Connection,
    ) -> None:
        """Attach one completed S13 acquisition without exposing queue tables."""

        fingerprint = str(spectrum_hash).lower()
        if len(fingerprint) != 64 or any(char not in "0123456789abcdef" for char in fingerprint):
            raise SampleQueueError("spectrum_hash_invalid", "采集数据哈希无效")
        row = connection.execute(
            "SELECT * FROM sample_queue_items WHERE id=? AND queue_id=?",
            (item_id, queue_id),
        ).fetchone()
        if row is None:
            raise SampleQueueError("queue_item_not_found", "队列项不存在", status_code=404)
        if row["spectrum_hash"] not in (None, fingerprint):
            raise SampleQueueError(
                "queue_item_already_acquired",
                "队列项已经关联另一份采集数据",
                details={"existing_hash": row["spectrum_hash"]},
                status_code=409,
            )
        now = utc_now()
        connection.execute(
            "UPDATE sample_queue_items SET spectrum_hash=?, updated_at=? WHERE id=?",
            (fingerprint, now, item_id),
        )
        queue_status = self._refresh_status(connection, queue_id, now)
        self._audit(
            connection,
            actor,
            "sample_queue.acquisition.attach",
            item_id,
            {"queue_id": queue_id, "spectrum_hash": fingerprint, "queue_status": queue_status},
        )

    @_queue_mutation
    def delete_item(self, queue_id: int, item_id: int, actor: int | None) -> dict[str, Any]:
        now = utc_now()
        with self.database.write() as db:
            row = db.execute(
                "SELECT * FROM sample_queue_items WHERE id=? AND queue_id=?", (item_id, queue_id)
            ).fetchone()
            if not row:
                raise SampleQueueError("queue_item_not_found", "队列项不存在", status_code=404)
            self._assert_removable(db, row)
            db.execute("DELETE FROM sample_queue_items WHERE id=?", (item_id,))
            self._renumber(db, queue_id)
            self._refresh_status(db, queue_id, now)
            self._audit(
                db, actor, "sample_queue.item.delete", item_id, {"queue_id": queue_id, "pre_name": row["pre_name"]}
            )
        return self.get(queue_id)

    @_queue_mutation
    def clear(self, queue_id: int, actor: int | None) -> dict[str, Any]:
        now = utc_now()
        with self.database.write() as db:
            if not db.execute("SELECT 1 FROM sample_queues WHERE id=?", (queue_id,)).fetchone():
                raise SampleQueueError("queue_not_found", "队列不存在", status_code=404)
            for item in self._items(db, queue_id):
                self._assert_removable(db, item)
            db.execute("DELETE FROM sample_queue_items WHERE queue_id=?", (queue_id,))
            self._refresh_status(db, queue_id, now)
            self._audit(db, actor, "sample_queue.clear", queue_id, {})
        return self.get(queue_id)

    def import_sam(self, path: Path, actor: int | None, queue_name: str | None = None) -> dict[str, Any]:
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise SampleQueueError("sam_source_unreadable", "无法读取 SAM 文件", details={"path": str(path)}) from exc
        return self.import_bytes(
            raw, actor, queue_name or path.stem, str(path.resolve()), source_mtime_ms=int(path.stat().st_mtime * 1000)
        )

    @_queue_mutation
    def import_bytes(
        self,
        raw: bytes,
        actor: int | None,
        queue_name: str,
        source_name: str = "upload.sam",
        *,
        source_mtime_ms: int | None = None,
        encoding: str | None = None,
        replace_revision: str | None = None,
    ) -> dict[str, Any]:
        fingerprint = hashlib.sha256(raw).hexdigest()
        try:
            records, encoding = _resolve_sam(raw, encoding)
        except SampleQueueError as exc:
            if exc.code != 'sam_encoding_ambiguous':
                raise
            # Remember only the confirmed decoding, never the queue's editable values.
            with self.database.read() as db:
                previous = db.execute(
                    "SELECT json_extract(details_json,'$.encoding') FROM audit_events "
                    "WHERE action='sample_queue.sam_import' AND json_extract(details_json,'$.sha256')=? "
                    "ORDER BY id DESC LIMIT 1", (fingerprint,)).fetchone()
            if not previous or previous[0] not in {'gb18030', 'utf-8-sig'}:
                raise
            records, encoding = _resolve_sam(raw, previous[0])
        items = [
            {"source_name": record["source_name"], "pre_name": record["name"], "repeats": record["repeats"]}
            for record in records
        ]
        # 解析和全部条目校验先完成，再打开写事务；非法文件不能替换现有队列。
        normalized_items = self._validate_items(items)
        return self._import_items(queue_name, normalized_items, 10, actor, replace_revision, 'sam', {
            "path": source_name, "sha256": fingerprint, "bytes": len(raw), "modified_at_ms": source_mtime_ms,
            "encoding": encoding, "parser_version": "sam-v2", "records": len(records),
            "expanded_bands": sum(item["expanded_bands"] for item in normalized_items),
            "normalized_standards": sum(item["normalized_standard"] for item in records),
        })

    def _import_items(self, name, items, name_length, actor, replace_revision, file_type, audit):
        fingerprint = audit['sha256']
        with self.database.write() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT * FROM sample_queues WHERE source_sha256=?', (fingerprint,)).fetchone()
            # Workbook imports already create a separate queue on filename collisions.
            if existing is None and file_type == 'sam':
                existing = db.execute(
                    "SELECT * FROM sample_queues WHERE name=? AND status='draft' ORDER BY id LIMIT 1", (name.strip(),)
                ).fetchone()
            now = utc_now()
            if existing is None:
                if replace_revision:
                    raise SampleQueueError('queue_import_changed', '原队列已变化，请重新打开文件', status_code=409)
                queue_id = self._insert_queue(db, name, items, actor, fingerprint, name_length, now)
            else:
                queue_id = existing['id']
                before = self._items(db, queue_id)
                def values(row):
                    return None if row is None else {
                        'name': row['pre_name'], 'post_name': row.get('post_name'), 'repeats': row['repeats']}
                differences = [
                    {'line': index, 'current': values(old), 'incoming': values(new)}
                    for index, (old, new) in enumerate(zip_longest(before, items), 1) if values(old) != values(new)
                ]
                same_source = existing['source_sha256'] == fingerprint
                if same_source and not differences:
                    return self.get(queue_id)
                revision = hashlib.sha256(json.dumps(
                    [dict(existing), before, fingerprint, items, name_length], sort_keys=True
                ).encode()).hexdigest()
                if replace_revision and replace_revision != revision:
                    raise SampleQueueError('queue_import_changed', '队列或样号文件已变化，请重新打开文件核对', status_code=409)
                if not replace_revision:
                    raise SampleQueueError('queue_import_confirmation_required', '请核对样号差异后再替换队列',
                        details={'queue_id': queue_id, 'queue_name': existing['name'], 'same_source': same_source,
                                 'revision': revision, 'differences': differences,
                                 'current_count': len(before), 'incoming_count': len(items)}, status_code=409)
                if differences:
                    self._replace_items(db, queue_id, items, now)
                    if file_type == 'xlsx':
                        db.execute("INSERT INTO sample_queue_options VALUES (?,?) ON CONFLICT(queue_id) "
                                   "DO UPDATE SET name_length=excluded.name_length", (queue_id, name_length))
                db.execute('UPDATE sample_queues SET source_sha256=?,updated_at=? WHERE id=?', (fingerprint, now, queue_id))
                self._audit(db, actor, 'sample_queue.update', queue_id, {
                    'record_count': len(items), 'previous_source_sha256': existing['source_sha256'],
                    'confirmed_revision': revision, 'changed_rows': len(differences),
                })
            self._audit(db, actor, f'sample_queue.{file_type}_import', queue_id, audit)
        return self.get(queue_id)

    def export_sam(self, queue_id: int) -> tuple[bytes, str]:
        queue = self.get(queue_id)
        # 旧 SAM 名称槽只有 10 字节，超长新版样号不得写成不兼容文件。
        output = write_sample_numbers([{"name": item["pre_name"], "repeats": item["repeats"]} for item in queue["items"]])
        return output, hashlib.sha256(output).hexdigest()

    @_queue_mutation
    def import_workbook(self, content: bytes, actor: int, queue_name: str, source_name: str,
                        source_mtime_ms: int | None, *, replace_revision: str | None = None) -> dict[str, Any]:

        from .sample_workbook import read_sample_workbook

        records, name_length = read_sample_workbook(content)
        items = self._validate_items(records, name_length)
        fingerprint = hashlib.sha256(content).hexdigest()
        return self._import_items(queue_name, items, name_length, actor, replace_revision, 'xlsx', {
            "path": source_name, "sha256": fingerprint, "bytes": len(content), "modified_at_ms": source_mtime_ms,
            "parser_version": "xlsx-v1", "records": len(records),
        })

    def export_workbook(self, queue_id: int) -> tuple[bytes, str]:

        queue = self.get(queue_id)
        from .sample_workbook import write_sample_workbook

        output = write_sample_workbook([{"name": item["pre_name"], "repeats": item["repeats"]} for item in queue["items"]],
                                       queue["name_length"])
        return output, hashlib.sha256(output).hexdigest()

    @staticmethod
    def _validate_items(items: list[dict[str, Any]], name_length: int = 10) -> list[dict[str, Any]]:
        normalize_name("", name_length)
        if len(items) > 1000:
            raise SampleQueueError("sample_queue_too_large", "样品记录超过 1000 条")
        normalized = []
        for position, item in enumerate(items):
            try:
                name, normalized_standard = normalize_name(str(item.get("pre_name", item.get("name", ""))), name_length)
                if item.get("post_name"):
                    normalize_name(str(item["post_name"]), name_length)
            except SampleQueueError as exc:
                if exc.code != "sample_name_too_long":
                    raise
                raise SampleQueueError(
                    exc.code, f"第 {position + 1} 项{exc.message}", details={**exc.details, "position": position}
                ) from exc
            repeats = int(item.get("repeats", 0))
            if repeats < 0 or repeats > 10:
                raise SampleQueueError("repeat_invalid", "重复次数必须在 0 到 10 之间")
            normalized.append(
                {
                    "id": item.get("id"),
                    "source_name": str(item.get("source_name", name)),
                    "pre_name": name,
                    "repeats": repeats,
                    "expanded_bands": repeats if repeats else 1,
                    "post_name": item.get("post_name"),
                    "spectrum_hash": item.get("spectrum_hash"),
                    "normalized_standard": normalized_standard,
                }
            )
        return normalized

    @staticmethod
    def _assert_removable(db, item) -> None:
        if item["spectrum_hash"]:
            raise SampleQueueError("queue_item_in_use", "队列项已关联采集，不能删除、清空或替换", status_code=409)

    @staticmethod
    def _replace_items(db, queue_id: int, items: list[dict[str, Any]], now: str) -> None:
        previous = {
            row["id"]: row for row in db.execute("SELECT * FROM sample_queue_items WHERE queue_id=?", (queue_id,))
        }
        ids = [item["id"] for item in items if item.get("id") is not None]
        if len(ids) != len(set(ids)) or any(identifier not in previous for identifier in ids):
            raise SampleQueueError("queue_item_identity_invalid", "队列项 ID 重复或不属于当前队列")
        for identifier, old in previous.items():
            if identifier not in ids:
                SampleQueueService._assert_removable(db, old)
                db.execute("DELETE FROM sample_queue_items WHERE id=?", (identifier,))
        # Move retained rows beyond the final range before applying the requested order.
        offset = max([row["position"] for row in previous.values()] + [0]) + len(items) + 1
        db.execute("UPDATE sample_queue_items SET position=position+? WHERE queue_id=?", (offset, queue_id))
        for position, item in enumerate(items):
            identifier = item.get("id")
            if identifier is None:
                db.execute(
                    (
                        "INSERT INTO sample_queue_items(queue_id,position,source_name,pre_name,post_name,"
                        "repeats,expanded_bands,spectrum_hash,created_at,updated_at) VALUES "
                        "(?,?,?,?,?,?,?,?,?,?)"
                    ),
                    (
                        queue_id,
                        position,
                        item["source_name"],
                        item["pre_name"],
                        item.get("post_name"),
                        item["repeats"],
                        item["expanded_bands"],
                        item.get("spectrum_hash"),
                        now,
                        now,
                    ),
                )
            else:
                old = previous[identifier]
                if old["spectrum_hash"] and (item["pre_name"] != old["pre_name"] or item["repeats"] != old["repeats"]):
                    raise SampleQueueError(
                        "queue_item_in_use", "已关联采集项仅可排序；改名请使用采后命名", status_code=409
                    )
                db.execute(
                    "UPDATE sample_queue_items SET position=?,pre_name=?,repeats=?,expanded_bands=?,updated_at=? WHERE id=?",
                    (position, item["pre_name"], item["repeats"], item["expanded_bands"], now, identifier),
                )

    @staticmethod
    def _renumber(db, queue_id: int) -> None:
        rows = db.execute(
            "SELECT id FROM sample_queue_items WHERE queue_id=? ORDER BY position, id", (queue_id,)
        ).fetchall()
        for position, row in enumerate(rows):
            db.execute("UPDATE sample_queue_items SET position=? WHERE id=?", (position, row["id"]))

    @staticmethod
    def _audit(db, actor: int | None, action: str, target_id: int, details: dict[str, Any]) -> None:
        db.execute(
            (
                "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, "
                "details_json, created_at) VALUES (?, ?, 'sample_queue', ?, ?, ?)"
            ),
            (actor, action, target_id, json.dumps(details, ensure_ascii=False, separators=(",", ":")), utc_now()),
        )

    def release_acquisition(self, queue_id: int, item_id: int, fingerprint: str | None, *, connection: sqlite3.Connection) -> None:
        row = connection.execute("SELECT spectrum_hash FROM sample_queue_items WHERE queue_id=? AND id=?", (queue_id, item_id)).fetchone()
        if row is not None and row[0] == fingerprint and fingerprint is not None:
            connection.execute("UPDATE sample_queue_items SET spectrum_hash=NULL, updated_at=? WHERE id=?", (utc_now(), item_id))
            self._refresh_status(connection, queue_id, utc_now())
