"""SQLite metadata and immutable per-record audio files."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from uuid import uuid4


def now():
    return datetime.now(timezone.utc).isoformat()


class VoiceStore:
    def __init__(self, root: Path):
        self.root = root

    @contextmanager
    def database(self):
        self.root.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.root / "library.sqlite3", timeout=15)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS samples (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS versions (
                id TEXT NOT NULL, version INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY(id, version)
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS bindings (character TEXT PRIMARY KEY, voice TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS remote_voices (
                id TEXT NOT NULL, version INTEGER NOT NULL, provider TEXT NOT NULL, voice TEXT NOT NULL,
                PRIMARY KEY(id, version, provider)
            )""")
            yield db

    def sample(self, sample_id, filename=None):
        with self.database() as db:
            row = db.execute("SELECT data FROM samples WHERE id=?", (str(sample_id),)).fetchone()
        if not row:
            raise LookupError("음원을 찾을 수 없습니다.")
        data = json.loads(row[0])
        if filename is None:
            return data
        known = {"representative.wav", data["original"], *(f"ref-{row['targetSeconds']}.wav" for row in data["derivatives"])}
        path = self.root / str(sample_id) / filename
        if filename not in known or not path.is_file():
            raise LookupError("음원 파일을 찾을 수 없습니다.")
        return path

    def add_sample(self, original, representative, derived, record):
        sample_id = str(uuid4())
        directory = self.root / sample_id
        directory.mkdir(parents=True)
        extension = "wav" if original.startswith(b"RIFF") and original[8:12] == b"WAVE" else "mp3"
        original_name = f"original.{extension}"
        files = {original_name: original, "representative.wav": representative}
        variants = []
        for target, (content, duration) in derived.items():
            name = f"ref-{target}.wav"
            files[name] = content
            variants.append({"targetSeconds": target, "duration": duration, "file": name})
        data = {**record, "id": sample_id, "original": original_name, "derivatives": variants, "createdAt": now()}
        try:
            for name, content in files.items():
                (directory / name).write_bytes(content)
            with self.database() as db:
                db.execute("INSERT INTO samples VALUES (?,?)", (sample_id, json.dumps(data, ensure_ascii=False)))
        except Exception:
            for name in files:
                (directory / name).unlink(missing_ok=True)
            directory.rmdir()
            raise
        return data

    def voice(self, voice_id, version=None):
        with self.database() as db:
            if version is None:
                row = db.execute("SELECT data FROM versions WHERE id=? ORDER BY version DESC LIMIT 1",
                                 (str(voice_id),)).fetchone()
            else:
                row = db.execute("SELECT data FROM versions WHERE id=? AND version=?",
                                 (str(voice_id), version)).fetchone()
        if not row:
            raise LookupError("보이스 에셋 또는 버전을 찾을 수 없습니다.")
        return json.loads(row[0])

    def save_voice(self, sample_id, profile, active, voice_id=None):
        sample = self.sample(sample_id)
        if sample["kind"] == "dialogue":
            raise ValueError("대사 음원은 대표 음원으로 지정할 수 없습니다.")
        with self.database() as db:
            db.execute("BEGIN IMMEDIATE")
            latest = db.execute("SELECT MAX(version) FROM versions WHERE id=?", (str(voice_id),)).fetchone()[0]
            if voice_id and latest is None:
                raise LookupError("보이스 에셋을 찾을 수 없습니다.")
            voice_id = str(voice_id or uuid4())
            version = (latest or 0) + 1
            data = {"id": voice_id, "version": version, "sampleId": str(sample_id), "profile": profile,
                    "active": active, "updatedAt": now(), "model": sample["model"],
                    "emotionSamples": []}
            db.execute("INSERT INTO versions VALUES (?,?,?)",
                       (voice_id, version, json.dumps(data, ensure_ascii=False)))
        return data

    def library(self):
        with self.database() as db:
            voices = db.execute("""SELECT v.data FROM versions v JOIN
                (SELECT id, MAX(version) AS current FROM versions GROUP BY id) newest
                ON v.id=newest.id AND v.version=newest.current ORDER BY v.rowid DESC""").fetchall()
            bindings = dict(db.execute("SELECT character, voice FROM bindings"))
        return {"voices": [json.loads(row[0]) for row in voices], "bindings": bindings}

    def history(self, voice_id):
        self.voice(voice_id)
        with self.database() as db:
            rows = db.execute("SELECT data FROM versions WHERE id=? ORDER BY version DESC",
                              (str(voice_id),)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def samples(self, offset, limit):
        with self.database() as db:
            rows = db.execute("SELECT data FROM samples ORDER BY rowid DESC LIMIT ? OFFSET ?",
                              (limit + 1, offset)).fetchall()
            samples = [json.loads(row[0]) for row in rows[:limit]]
            uploads = [sample["id"] for sample in samples if sample["kind"] == "upload"]
            uploaded_names = {}
            if uploads:
                parameters = ", ".join("?" for _ in uploads)
                for sample_id, name in db.execute(f"""
                    SELECT json_extract(data, '$.sampleId'), json_extract(data, '$.profile.name')
                    FROM versions WHERE json_extract(data, '$.sampleId') IN ({parameters})
                    ORDER BY rowid DESC
                """, uploads):
                    uploaded_names.setdefault(sample_id, name)
            for sample in samples:
                name = (sample.get("profile") or {}).get("name")
                if not name and sample.get("voiceId"):
                    version = db.execute(
                        "SELECT json_extract(data, '$.profile.name') FROM versions WHERE id=? AND version=?",
                        (sample["voiceId"], sample["voiceVersion"]),
                    ).fetchone()
                    name = version[0] if version else None
                sample["characterName"] = name or uploaded_names.get(sample["id"])
        return {"samples": samples,
                "nextOffset": offset + limit if len(rows) > limit else None}

    def bind(self, character, voice_id):
        if not re.fullmatch(r"[1-9][0-9]*", character):
            raise ValueError("캐릭터 에셋 ID를 확인하세요.")
        if voice_id and not self.voice(voice_id)["active"]:
            raise ValueError("사용 중지된 보이스입니다.")
        with self.database() as db:
            if voice_id:
                db.execute("INSERT OR REPLACE INTO bindings VALUES (?,?)", (character, str(voice_id)))
            else:
                db.execute("DELETE FROM bindings WHERE character=?", (character,))

    def remote_voice(self, voice_id, version, provider, remote_id=None):
        key = str(voice_id), version, provider
        with self.database() as db:
            if remote_id:
                db.execute("INSERT OR IGNORE INTO remote_voices VALUES (?,?,?,?)", (*key, remote_id))
            row = db.execute("SELECT voice FROM remote_voices WHERE id=? AND version=? AND provider=?", key).fetchone()
        return row[0] if row else None
