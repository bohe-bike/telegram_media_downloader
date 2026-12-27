#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Web 整理计划执行接口空选择保护测试（无 Flask 环境亦可运行）。"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path
from typing import Any, Callable, List, Optional


def _load_parse_organize_entry_ids() -> Callable[..., List[str]]:
    web_path = Path(__file__).resolve().parents[2] / "module" / "web.py"
    source = web_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(web_path))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "parse_organize_entry_ids":
            mod = ast.Module(body=[node], type_ignores=[])
            ns: dict[str, Any] = {}
            exec(compile(mod, str(web_path), "exec"), ns)
            return ns["parse_organize_entry_ids"]
    raise AssertionError("module/web.py 缺少 parse_organize_entry_ids")


class OrganizeWebGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.parse = staticmethod(_load_parse_organize_entry_ids())

    def test_rejects_empty_missing_and_invalid_entry_ids(self) -> None:
        cases = [
            ({}, None, None),
            ({"entry_ids": []}, None, None),
            ({"entry_ids": None}, None, None),
            ({"entry_ids": ["", "   "]}, None, None),
            ({"entry_ids": "single-id"}, None, None),
            ({}, ["", " "], None),
        ]
        for payload, args_ids, form_ids in cases:
            with self.subTest(payload=payload, args_ids=args_ids, form_ids=form_ids):
                with self.assertRaises(ValueError):
                    self.parse(payload, args_ids=args_ids, form_ids=form_ids)

    def test_accepts_explicit_ids_and_deduplicates(self) -> None:
        self.assertEqual(self.parse({"entry_ids": ["id-1"]}), ["id-1"])
        self.assertEqual(
            self.parse({"entry_ids": ["id-1", " id-2 ", "id-1"]}),
            ["id-1", "id-2"],
        )
        self.assertEqual(self.parse({}, args_ids=["a1", "a2"]), ["a1", "a2"])
        self.assertEqual(self.parse({}, form_ids=["f1"]), ["f1"])

    def test_organizer_empty_list_does_not_select_all(self) -> None:
        org_path = Path(__file__).resolve().parents[2] / "module" / "organizer.py"
        text = org_path.read_text(encoding="utf-8")
        self.assertNotIn("not entry_ids or entry[\"id\"] in entry_ids", text)
        self.assertGreaterEqual(text.count("entry_ids is None or entry[\"id\"] in entry_ids"), 2)


if __name__ == "__main__":
    unittest.main()
