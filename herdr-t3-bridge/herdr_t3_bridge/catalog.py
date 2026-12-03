"""Read-only Windows Herdr project catalog loader with exact directoryKey parity."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any


CATALOG_KEY = "cli-projects.catalog"
_TRAILING_SEP_RE = re.compile(r"[\\/]+$")


def directory_key(machine: str | None, folder: str | None) -> str:
    m = machine or ""
    raw = folder or ""
    path = _TRAILING_SEP_RE.sub("", raw)
    if not m:
        path = path.replace("\\", "/").lower()
    return json.dumps([m, path], ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class GroupRecord:
    id: str
    name: str
    parent: str | None


@dataclass(frozen=True)
class ProjectRecord:
    id: str
    name: str
    folder: str
    machine: str
    group: str | None
    tool: str | None = None


@dataclass(frozen=True)
class CatalogData:
    groups: tuple[GroupRecord, ...]
    projects: tuple[ProjectRecord, ...]

    def group_path(self, group_id: str | None) -> str:
        by_id = {g.id: g for g in self.groups}
        parts: list[str] = []
        seen: set[str] = set()
        curr = group_id
        while curr and curr in by_id and curr not in seen:
            seen.add(curr)
            parts.append(by_id[curr].name)
            curr = by_id[curr].parent
        parts.reverse()
        return " / ".join(parts)

    def find_project_by_folder(self, folder: str, machine: str = "wsl") -> ProjectRecord | None:
        key = directory_key(machine, folder)
        for proj in self.projects:
            if proj.machine == machine and directory_key(proj.machine, proj.folder) == key:
                return proj
        return None


def load_catalog(shared_json_path: str) -> CatalogData | None:
    if not shared_json_path or not os.path.isfile(shared_json_path):
        return None
    try:
        with open(shared_json_path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    raw = payload.get(CATALOG_KEY)
    if not isinstance(raw, dict):
        return None

    groups: list[GroupRecord] = []
    for g in raw.get("groups") or []:
        if isinstance(g, dict) and isinstance(g.get("id"), str) and isinstance(g.get("name"), str):
            parent = g.get("parent")
            groups.append(GroupRecord(id=g["id"], name=g["name"], parent=parent if isinstance(parent, str) else None))

    projects: list[ProjectRecord] = []
    for p in raw.get("projects") or []:
        if isinstance(p, dict) and isinstance(p.get("id"), str) and isinstance(p.get("name"), str):
            projects.append(
                ProjectRecord(
                    id=p["id"],
                    name=p["name"],
                    folder=str(p.get("folder") or ""),
                    machine=str(p.get("machine") or ""),
                    group=p.get("group") if isinstance(p.get("group"), str) else None,
                    tool=p.get("tool") if isinstance(p.get("tool"), str) else None,
                )
            )
    return CatalogData(groups=tuple(groups), projects=tuple(projects))
