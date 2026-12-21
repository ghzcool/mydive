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



def test_search_files_clips_lines_total_output_and_skips_large_binary_files(tmp_path):
    from mydive.tools.file_tools import SearchFilesTool

    (tmp_path / "many.txt").write_text(
        "\n".join(f"needle line {i} " + ("x" * 1000) for i in range(80)),
        encoding="utf-8",
    )
    (tmp_path / "huge.log").write_text("needle huge\n" * 100000, encoding="utf-8")
    (tmp_path / "binary.dat").write_bytes(b"\x00needle\x00")
    tool = SearchFilesTool(
        {
            "_root": str(tmp_path),
            "max_file_bytes": 200_000,
            "max_line_chars": 120,
            "max_output_chars": 3000,
        }
    )
    result = tool.run(query="needle", max_results=40)
    assert len(result.text) <= 3000
    assert "Results: " in result.text and "shown of 80 found" in result.text
    assert "output budget 3000 chars" in result.text or "max_results 40" in result.text
    assert "skipped_large_files=1" in result.text
    assert "skipped_binary_files=1" in result.text
    assert "huge.log" not in result.text
    # Individual matching lines are clipped (not the full 1000-char lines).
    data_lines = [line for line in result.text.splitlines() if "many.txt:" in line]
    assert data_lines and all(len(line) < 500 for line in data_lines)
    assert any("chars]" in line for line in data_lines)

    limited = SearchFilesTool({"_root": str(tmp_path), "max_file_bytes": 200_000}).run(
        query="needle", max_results=2
    )
    assert "2 shown of 80 found" in limited.text and "max_results 2 reached" in limited.text


def test_search_files_empty_result_header(tmp_path):
    (tmp_path / "a.txt").write_text("nothing here\n", encoding="utf-8")
    result = SearchFilesTool({"_root": str(tmp_path)}).run(query="absent_token")
    assert "Results: 0 shown of 0 found" in result.text


def test_list_dir_and_file_info_tools(tmp_path):
    from mydive.tools.file_tools import FileInfoTool, ListDirTool

    (tmp_path / "folder").mkdir()
    (tmp_path / "folder" / "inner.txt").write_text("hello", encoding="utf-8")
    (tmp_path / "a.txt").write_text("Первая строка\nВторая строка\n", encoding="utf-8")
    (tmp_path / ".hidden").write_text("x", encoding="utf-8")
    (tmp_path / "cp.txt").write_bytes("Привет\nМир\n".encode("cp1251"))
    (tmp_path / "bin.dat").write_bytes(b"\x00\x01\x02abc")

    listed = ListDirTool({"_root": str(tmp_path)}).run()
    assert "Directory:" in listed.text and "Entries: 4" in listed.text
    assert "[DIR]  folder" in listed.text and "[FILE]" in listed.text
    assert "a.txt" in listed.text and ".hidden" not in listed.text
    with_hidden = ListDirTool({"_root": str(tmp_path)}).run(include_hidden=True)
    assert ".hidden" in with_hidden.text

    info = FileInfoTool({"_root": str(tmp_path)}).run("a.txt")
    assert "Type: file" in info.text and "Size:" in info.text
    assert "Encoding: utf-8" in info.text and "Lines: 2" in info.text
    cp_info = FileInfoTool({"_root": str(tmp_path)}).run("cp.txt")
    assert "Encoding: cp1251" in cp_info.text and "Lines: 2" in cp_info.text
    bin_info = FileInfoTool({"_root": str(tmp_path)}).run("bin.dat")
    assert "Encoding: binary" in bin_info.text
    dir_info = FileInfoTool({"_root": str(tmp_path)}).run("folder")
    assert "Type: directory" in dir_info.text and "Entries: 1" in dir_info.text
