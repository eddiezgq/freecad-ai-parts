"""开源整机模板的模型下载（ADR-0142 第 8 节四）：按固定提交只下这台机器人用到的文件，存到本机缓存，不进仓库。

- 只认 MuJoCo Menagerie 的 MJCF：先下模型文件，按 <compiler> 的 meshdir/texturedir/assetdir 与 <include>、<mesh>、
  <texture>、<hfield>、<skin> 找出它用到的文件，逐个从 raw.githubusercontent.com 按固定提交下载；同时下模型文件夹里的 LICENSE。
- 下过的（缓存里有完成标记）不再下。
- 取文件的函数可以换（测试用假的，不联网）。
"""

from __future__ import annotations

import json
import posixpath
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping
from pathlib import Path

DEFAULT_ROOT = Path.home() / ".freecad-ai-parts" / "cache" / "templates"
MARK = ".fap-complete.json"
RAW = "https://raw.githubusercontent.com/{owner}/{repo}/{commit}/{path}"
TEXTURE_ATTRS = ("file", "fileright", "fileleft", "fileup", "filedown", "filefront", "fileback")
Fetch = Callable[[str], bytes]


class FetchError(RuntimeError):
    pass


def http_fetch(url: str, timeout: float = 60.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "freecad-ai-parts"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _owner_repo(repo: str) -> tuple[str, str]:
    parts = repo.rstrip("/").split("/")
    return parts[-2], parts[-1]


def folder(t: Mapping, root: Path = DEFAULT_ROOT) -> Path:
    """这台模板在缓存里的目录（按仓库与固定提交分开）"""
    s = t["source"]
    owner, repo = _owner_repo(s["repo"])
    return Path(root) / f"{owner}__{repo}@{s['commit'][:12]}"


def cached(t: Mapping, root: Path = DEFAULT_ROOT) -> Path | None:
    """下好了就返回本机模型文件路径，否则 None"""
    base = folder(t, root)
    mark = base / posixpath.dirname(t["source"]["model_path"]) / MARK
    if not mark.exists():
        return None
    model = base / t["source"]["model_path"]
    return model if model.exists() else None


def _inside(path: str, model_dir: str) -> str:
    p = posixpath.normpath(path)
    if posixpath.isabs(p) or not (p + "/").startswith(model_dir.rstrip("/") + "/"):
        raise FetchError(f"模型引用了模型文件夹以外的文件：{path}")
    return p


def assets(xml: bytes, model_dir: str, dirs: dict[str, str] | None = None) -> tuple[list[str], list[str], dict[str, str]]:
    """一份 MJCF 用到的文件（相对仓库根）：(资源文件, 要接着读的 include 文件, 目录设置)"""
    root = ET.fromstring(xml)
    d = dict(dirs or {"meshdir": "", "texturedir": ""})
    for c in root.iter("compiler"):
        a = c.get("assetdir")
        if a is not None:
            d["meshdir"] = d["texturedir"] = a
        for k in ("meshdir", "texturedir"):
            if c.get(k) is not None:
                d[k] = c.get(k)

    def at(sub: str, name: str) -> str:
        return _inside(posixpath.join(model_dir, sub, name), model_dir)

    files, includes = [], []
    for el in root.iter("include"):
        includes.append(at("", el.get("file")))
    for tag, key in (("mesh", "meshdir"), ("hfield", "meshdir"), ("skin", "meshdir")):
        for el in root.iter(tag):
            if el.get("file"):
                files.append(at(d[key], el.get("file")))
    for el in root.iter("texture"):
        for a in TEXTURE_ATTRS:
            if el.get(a):
                files.append(at(d["texturedir"], el.get(a)))
    return files, includes, d


def download(t: Mapping, fetch: Fetch = http_fetch, root: Path = DEFAULT_ROOT,
             progress: Callable[[int, int], None] | None = None) -> Path:
    """按固定提交下载模型及其用到的文件；返回本机模型文件路径"""
    s = t["source"]
    if s["origin"] != "menagerie":
        raise FetchError("这一步只能放 MuJoCo Menagerie 的模型（MJCF）；URDF 模型以后再做")
    hit = cached(t, root)
    if hit is not None:
        return hit
    owner, repo = _owner_repo(s["repo"])
    base = folder(t, root)

    def get(path: str) -> bytes:
        url = RAW.format(owner=owner, repo=repo, commit=s["commit"], path=path)
        try:
            data = fetch(url)
        except Exception as exc:
            raise FetchError(f"下载 {path} 失败：{exc}") from exc
        out = base / path
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        return data

    model_dir = posixpath.dirname(s["model_path"])
    todo, done, files, dirs = [s["model_path"]], set(), [], None
    while todo:                                          # 模型文件与它 include 的文件
        x = todo.pop(0)
        if x in done:
            continue
        done.add(x)
        found, inc, dirs_x = assets(get(x), model_dir, dirs)
        if dirs is None:
            dirs = dirs_x                                # 目录设置以主模型为准
        files += found
        todo += inc
    files = sorted(set(files))
    for i, f in enumerate(files):
        get(f)
        if progress:
            progress(i + 1, len(files))
    lic = posixpath.join(model_dir, "LICENSE")
    try:
        get(lic)
    except FetchError:
        lic = None                                       # 个别模型文件夹没有 LICENSE：许可证以索引里登记的为准
    (base / model_dir / MARK).write_text(json.dumps({"commit": s["commit"], "files": [s["model_path"], *files],
                                                     "license_file": lic}, ensure_ascii=False), encoding="utf-8")
    return base / s["model_path"]
