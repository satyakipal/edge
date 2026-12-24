"""Documents people attach to servers. The files are in the Edge database (GridFS), so updates never touch them."""
import re
from typing import List, Optional

from bson import ObjectId
from gridfs import GridFSBucket
from pymongo.errors import DuplicateKeyError

from .db import oid, utcnow
from .rbac import can_edit, is_super_admin

MAX_MB = 25
TYPES = {
    "PDF": ("pdf",), "Word": ("doc", "docx", "odt", "rtf"), "Excel": ("xls", "xlsx", "xlsm", "ods", "csv"),
    "PowerPoint": ("ppt", "pptx", "odp"), "Diagram": ("vsd", "vsdx", "drawio"),
    "Image": ("png", "jpg", "jpeg", "gif", "bmp", "webp"), "Email": ("msg", "eml"),
    "Text": ("txt", "md", "log", "json", "xml", "yaml", "yml", "properties", "conf", "cfg", "ini"),
    "Archive": ("zip", "gz", "tgz", "tar", "7z"),
}
KINDS = {ext: kind for kind, exts in TYPES.items() for ext in exts}


class DocumentError(ValueError):
    pass


def size_text(size: int) -> str:
    return "%.1f MB" % (size / 1024 ** 2) if size >= 1024 ** 2 else "%d KB" % max(1, round(size / 1024))


def can_delete(user, doc: dict) -> bool:
    """A Super Admin deletes any document, an editor the ones they uploaded."""
    return is_super_admin(user) or (can_edit(user) and doc["by"] == user.username)


def matching(terms: List[str], *fields) -> List[dict]:
    """Every word must be in one of the fields."""
    return [{"$or": [{f: {"$regex": re.escape(t)}} for f in fields]} for t in terms]


class Documents:
    def __init__(self, db):
        self.db, self.col, self.files = db, db.documents, GridFSBucket(db, "document_files")

    def add(self, server: dict, name: str, upload, user) -> dict:
        name = " ".join((name or "").split())
        file_name = re.sub(r"[\x00-\x1f\x7f]", "", (upload.filename if upload else "") or "").replace("\\", "/").split("/")[-1][-200:]
        ext = file_name.rpartition(".")[2].lower() if "." in file_name else ""
        if not file_name:
            raise DocumentError("Choose a file.")
        if not name:
            raise DocumentError("Give the document a name.")
        if len(name) > 120:
            raise DocumentError("Use 120 characters or fewer for the name.")
        if ext not in KINDS:
            raise DocumentError("Edge does not take this type of file. Use one of: %s." % ", ".join(sorted(KINDS)))
        key = {"server_id": server["_id"], "name_lower": name.lower()}
        taken = "This server already has a document named %s." % name
        if self.col.find_one(key):
            raise DocumentError(taken)
        doc = dict(key, _id=ObjectId(), name=name, file_name=file_name, file_lower=file_name.lower(), ext=ext, kind=KINDS[ext],
                   at=utcnow(), by=user.username, by_name=user.display_name)
        with self.files.open_upload_stream_with_id(doc["_id"], file_name) as out:
            for block in iter(lambda: upload.stream.read(1024 * 256), b""):
                out.write(block)
            doc["size"] = upload.stream.tell()
        problem = "This file is empty." if not doc["size"] else "Files can be up to %d MB." % MAX_MB if doc["size"] > MAX_MB * 1024 ** 2 else ""
        if not problem:
            try:
                self.col.insert_one(doc)
                return doc
            except DuplicateKeyError:
                problem = taken
        self.files.delete(doc["_id"])
        raise DocumentError(problem)

    def get(self, document_id) -> Optional[dict]:
        return self.col.find_one({"_id": oid(document_id)})

    def of(self, server: dict) -> List[dict]:
        return list(self.col.find({"server_id": server["_id"]}).sort("name_lower", 1))

    def find(self, terms: List[str], skip: int = 0, limit: int = 50) -> List[dict]:
        """Newest first. Each word is looked for in the document's name, its file name, and the server's name and IP."""
        query = []
        for t, either in zip(terms, matching(terms, "name_lower", "file_lower")):
            servers = [s["_id"] for s in self.db.servers.find(
                {"$or": [{"host_lower": {"$regex": re.escape(t)}}, {"ip": {"$regex": re.escape(t)}}]}, {"_id": 1})]
            query.append({"$or": either["$or"] + [{"server_id": {"$in": servers}}]})
        docs = list(self.col.find({"$and": query} if query else {}).sort("at", -1).skip(skip).limit(limit))
        servers = {s["_id"]: s for s in self.db.servers.find({"_id": {"$in": [d["server_id"] for d in docs]}},
                                                             {"host": 1, "ip": 1, "environment": 1})}
        return [dict(d, server=servers[d["server_id"]]) for d in docs if d["server_id"] in servers]

    def open(self, doc: dict):
        return self.files.open_download_stream(doc["_id"])

    def remove(self, doc: dict) -> None:
        self.col.delete_one({"_id": doc["_id"]})
        self.files.delete(doc["_id"])

    def remove_all(self, server: dict) -> None:
        for doc in self.of(server):
            self.remove(doc)
