"""Tests for read_file/write_file/edit_file/search_files tools."""

from __future__ import annotations

import pytest

from mydive.tools.file_tools import EditFileTool, ReadFileTool, SearchFilesTool, WriteFileTool


def test_file_write_read_encoding_and_line_range(tmp_path):
    writer = WriteFileTool({"_root": str(tmp_path)})
    reader = ReadFileTool({"_root": str(tmp_path)})
    text = "Первая строка\nВторая строка\nТретья строка\nЧетвёртая строка\n"
    result = writer.run("nested/файл.txt", text)
    assert "atomic replace" in result.text
    assert (tmp_path / "nested" / "файл.txt").read_text(encoding="utf-8") == text

    full = reader.run("nested/файл.txt")
    assert "Encoding: utf-8" in full.text
    assert "Lines: 1-4 of 4" in full.text
    assert "Вторая строка" in full.text

    part = reader.run("nested/файл.txt", start_line=2, end_line=3, line_numbers=True)
    assert "Lines: 2-3 of 4" in part.text
    assert "2: Вторая строка" in part.text and "3: Третья строка" in part.text
    assert "Первая строка" not in part.text and "Четвёртая строка" not in part.text

    writer.run("cp1251.txt", "Привет, кодировка\nвторая", encoding="cp1251")
    auto = reader.run("cp1251.txt")
    assert "Привет, кодировка" in auto.text
    explicit = reader.run("cp1251.txt", encoding="cp1251", start_line=1, end_line=1)
    assert "Encoding: cp1251" in explicit.text and "вторая" not in explicit.text


def test_edit_file_unique_replace_all_and_aliases(tmp_path):
    path = tmp_path / "edit.txt"
    path.write_text("alpha beta beta gamma", encoding="utf-8")
    editor = EditFileTool({"_root": str(tmp_path)})
    with pytest.raises(ValueError):
        editor.run("edit.txt", old="beta", new="B")
    result = editor.run("edit.txt", old="alpha", new="ALPHA")
    assert "1 replacement" in result.text
    assert path.read_text(encoding="utf-8") == "ALPHA beta beta gamma"
    result = editor.run("edit.txt", old_string="beta", new_string="B", replace_all=True)
    assert "2 replacement" in result.text
    assert path.read_text(encoding="utf-8") == "ALPHA B B gamma"
    with pytest.raises(ValueError):
        editor.run("edit.txt", old="missing", new="x")


def test_search_files_by_mask_and_content_then_read_range(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("import os\nVALUE = 1\nfind_me_here = True\n", encoding="utf-8")
    (tmp_path / "src" / "b.txt").write_text("find_me_here in text\n", encoding="utf-8")
    (tmp_path / "src" / "binary.bin").write_bytes(b"\x00find_me_here\x00")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "hidden.py").write_text("find_me_here\n", encoding="utf-8")
    tool = SearchFilesTool({"_root": str(tmp_path)})

    names = tool.run(pattern="*.py")
    assert "src" in names.text and "a.py" in names.text
    assert "hidden.py" not in names.text
    matches = tool.run(pattern="*.py", query="find_me_here")
    assert "a.py:3:" in matches.text
    assert "b.txt" not in matches.text
    regex_matches = tool.run(query=r"find_me_here\s*=\s*True", regex=True)
    assert "a.py:3:" in regex_matches.text
    assert "binary.bin" not in regex_matches.text
    # The returned line number can be used directly with read_file.
    read = ReadFileTool({"_root": str(tmp_path)}).run("src/a.py", start_line=3, end_line=3)
    assert "find_me_here = True" in read.text
