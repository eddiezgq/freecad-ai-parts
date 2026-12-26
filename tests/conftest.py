"""共用的测试夹具。

数据库测试读环境变量 FAP_TEST_DATABASE_URL；每个测试在独立的 schema 中运行，结束后删除。
本地未配置时跳过数据库测试；CI 中（环境变量 CI 存在）缺少配置则直接失败，避免测试被静默跳过。

标记 freecad 的测试需要能导入 FreeCAD：未安装时跳过；设置 FAP_REQUIRE_FREECAD=1 时（CI 的 freecad 作业）
导入失败即判失败（ADR-0032）。

写了“线索第 N 条”的测试文件自动打上 book 标记（书题回归关口，线索第 89 条，见 tools/book_regress.py）：
python -m pytest -m book 一条命令只跑这一组。
"""

import importlib.util
import os

os.environ.setdefault("FAP_LANG", "zh")   # 界面语言：测试按中文（ADR-0096 第 3 步；英文另有专门的测试）
import sys
import uuid

import pytest


@pytest.fixture(scope="session")
def db_url() -> str:
    url = os.environ.get("FAP_TEST_DATABASE_URL")
    if not url:
        if os.environ.get("CI"):
            pytest.fail("CI 中必须配置 FAP_TEST_DATABASE_URL，数据库测试不得跳过")
        pytest.skip("未配置 FAP_TEST_DATABASE_URL，跳过数据库测试")
    return url


@pytest.fixture()
def db(db_url: str):
    """每个测试一个全新的 schema，已执行迁移。"""
    import psycopg

    from kb.db import migrate

    schema = f"fap_test_{uuid.uuid4().hex[:12]}"
    conn = psycopg.connect(db_url, autocommit=True)
    conn.execute(f"CREATE SCHEMA {schema}")
    conn.execute(f"SET search_path TO {schema}, public")
    try:
        migrate(conn)
        yield conn
    finally:
        conn.execute(f"DROP SCHEMA {schema} CASCADE")
        conn.close()


def _freecad_available() -> bool:
    return importlib.util.find_spec("FreeCAD") is not None


def pytest_runtest_setup(item: pytest.Item) -> None:
    if item.get_closest_marker("freecad") is None or _freecad_available():
        return
    if os.environ.get("FAP_REQUIRE_FREECAD") == "1":
        pytest.fail("FAP_REQUIRE_FREECAD=1 但无法导入 FreeCAD，FreeCAD 测试不得跳过")
    pytest.skip("未安装 FreeCAD，跳过（CI 的 freecad 作业中运行）")


_BOOK_TAGS: dict = {}


def pytest_collection_modifyitems(config, items) -> None:
    """书题标记（线索第 89 条）：按测试文件源码里的“线索第 N 条”打 book 标记，标签记进 user_properties"""
    from tools.book_regress import clue_tags

    for item in items:
        path = getattr(item, "path", None)
        if path is None or not path.name.startswith("test_"):
            continue
        if path not in _BOOK_TAGS:
            try:
                _BOOK_TAGS[path] = clue_tags(path.read_text(encoding="utf-8"))
            except OSError:
                _BOOK_TAGS[path] = []
        if _BOOK_TAGS[path]:
            item.add_marker(pytest.mark.book)
            item.user_properties.append(("book_clues", ",".join(_BOOK_TAGS[path])))


@pytest.fixture(autouse=True)
def _forget_meshes():
    """有限元会记住最近几套网格（ADR-0335）；有的测试临时改划网格的规则，不能用上别的测试留下的"""
    solve = sys.modules.get("analysis.fea.solve")
    if solve is not None:
        solve._kept.clear()
    yield
