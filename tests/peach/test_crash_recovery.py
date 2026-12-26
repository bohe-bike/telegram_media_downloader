#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第六轮审核独立子进程崩溃恢复与事务完整性测试。

所有强制退出（``os._exit(99)``）均发生在独立 Python 子进程中，避免 ``finally``
掩盖中断现场；对可重试场景连续调用两次 ``startup()`` 验证幂等性。
"""

from __future__ import annotations

import csv
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import types
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

if "loguru" not in sys.modules:
    _loguru_stub = types.ModuleType("loguru")

    class _DummyLogger:
        def add(self, *args, **kwargs):
            return 0

        def remove(self, *args, **kwargs):
            return None

        def __getattr__(self, _name):
            return lambda *args, **kwargs: None

    _loguru_stub.logger = _DummyLogger()
    sys.modules["loguru"] = _loguru_stub

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from module import history_store, organizer
from module.peach import service as peach_service
from module.peach.config import PeachConfig
from module.peach.transfer import (
    MovePlan,
    ScanProgress,
    _UNDO_DEDUP_CACHE,
    append_undo_row_dedup,
    execute_plans,
    mark_undo_batch_status,
    review_archived_codes,
)


_SUBPROC_PREAMBLE = """
import json, os, sys, types
from pathlib import Path
if "loguru" not in sys.modules:
    _ls = types.ModuleType("loguru")
    class _DL:
        def add(self, *a, **kw): return 0
        def remove(self, *a, **kw): return None
        def __getattr__(self, _n): return lambda *a, **kw: None
    _ls.logger = _DL()
    sys.modules["loguru"] = _ls
sys.path.insert(0, os.environ["REPO_ROOT"])
from module import history_store, organizer
from module.peach import service as peach_service
from module.peach.config import PeachConfig
from module.peach import transfer

cfg_dict = json.loads(os.environ["PEACH_CFG_JSON"])
svc = peach_service.configure(PeachConfig(**cfg_dict))
svc.ensure_rules_file()
"""


class PeachCrashRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.downloads = self.root / "downloads"
        self.asmr_root = self.root / "asmr_library"
        self.library = self.root / "PeachVault"
        self.data_dir = self.root / "peach_data"
        for d in (self.downloads, self.asmr_root, self.library, self.data_dir):
            d.mkdir(parents=True)

        self.peach_cfg = PeachConfig(
            enable=True,
            library_root=str(self.library),
            external_sources_dir=str(self.downloads),
            rollback_roots=[str(self.downloads)],
            data_dir=str(self.data_dir),
            mounts={
                "/media/PeachVault": str(self.library),
                "/media/other": str(self.downloads),
            },
            auto_dislike_seconds=0,
            auto_organize_minutes=0,
            auto_clean_tags_minutes=0,
            maintenance_hours=0,
        )
        self.svc = peach_service.configure(self.peach_cfg)
        self.svc.ensure_rules_file()

        self.org_cfg = organizer.OrganizeConfig()
        self.org_cfg.enable = True
        self.org_cfg.sync_root = str(self.asmr_root)
        self.org_cfg.download_root = str(self.downloads)
        self.org_cfg.backup_dir = ".organize_backup"
        self.org_cfg.plan_file = str(self.root / "plan.json")
        self.org_cfg.meta_file = str(self.root / "meta.json")
        self.org_cfg.rules_file = str(self.root / "rules.json")
        self.org_cfg.scan_download_root = True
        self.org_cfg.scan_library_roots = True
        self.org_cfg.auto_learn_aliases = False
        self.org_cfg.media_rules.append(
            organizer.normalize_media_rule(
                {
                    "id": "peach_tg",
                    "name": "Peach TG",
                    "kind": "video",
                    "layout": "peach_vault",
                    "channels": ["TGChan"],
                    "target_root": str(self.library),
                    "peach_source_tag": "tg",
                    "peach_clean_names": True,
                    "peach_include_images": True,
                    "peach_by_author": True,
                }
            )
        )
        history_store.configure(str(self.root / "history.db"))
        organizer.configure(self.org_cfg)
        organizer.reset()

    def tearDown(self) -> None:
        organizer.reset()
        peach_service.reset()
        history_store.close()
        self.tmp.cleanup()

    def _touch(self, path: Path, content: bytes = b"video-data") -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def _peach_cfg_json(self) -> str:
        return json.dumps(
            {
                "enable": True,
                "library_root": str(self.library),
                "external_sources_dir": str(self.downloads),
                "rollback_roots": list(self.peach_cfg.rollback_roots),
                "data_dir": str(self.data_dir),
                "mounts": dict(self.peach_cfg.mounts),
                "auto_dislike_seconds": 0,
                "auto_organize_minutes": 0,
                "auto_clean_tags_minutes": 0,
                "maintenance_hours": 0,
            }
        )

    def _run_crash_subproc(self, body: str, extra_env: dict[str, str] | None = None) -> None:
        script = _SUBPROC_PREAMBLE + "\n" + textwrap.dedent(body)
        env = os.environ.copy()
        env["REPO_ROOT"] = str(REPO_ROOT)
        env["PEACH_CFG_JSON"] = self._peach_cfg_json()
        if extra_env:
            env.update(extra_env)
        proc = subprocess.run(
            [sys.executable, "-c", script],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(
            proc.returncode,
            99,
            f"子进程未按预期 os._exit(99) 退出: rc={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}",
        )

    def _rebuild_service(self) -> peach_service.PeachService:
        peach_service.reset()
        self.svc = peach_service.configure(self.peach_cfg)
        self.svc.ensure_rules_file()
        return self.svc

    # --- P0 #1: 启动恢复严格校验身份，绝不误移替换文件 ---

    def test_p0_undo_crash_video_first_replaced_file_frozen(self) -> None:
        vid = self._touch(self.downloads / "TGChan" / "auto_nfo_crash.mp4", b"orig-video-12345")
        organizer.build_plan(self.org_cfg)
        exec_res = organizer.execute_plan(self.org_cfg)
        self.assertTrue(exec_res["ok"])
        dst_vid = Path(exec_res["results"][0]["target"])
        dst_nfo = dst_vid.with_suffix(".nfo")
        log_name = Path(exec_res["results"][0]["backup"]).name

        # 手动洗标自动生成 NFO
        p_res = self.svc.clean_tags(
            {"execute": False, "create_missing_nfo": True, "backup_nfo": True},
            ScanProgress(),
        )
        self.svc.clean_tags(
            {
                "execute": True,
                "create_missing_nfo": True,
                "backup_nfo": True,
                "preview_id": p_res["preview_id"],
            },
            ScanProgress(),
        )
        self.assertTrue(dst_nfo.is_file())

        # 子进程回滚：视频移回 downloads 后立刻 os._exit(99)，NFO 仍在库中
        self._run_crash_subproc(
            """
            real_move = transfer.move_exclusive
            count = {"n": 0}
            def _crash_move(*args, **kwargs):
                res = real_move(*args, **kwargs)
                count["n"] += 1
                if count["n"] == 1:
                    os._exit(99)
                return res
            transfer.move_exclusive = _crash_move
            svc.run_undo_log(os.environ["LOG_NAME"])
            """,
            {"LOG_NAME": log_name},
        )
        self.assertTrue(vid.is_file() and not dst_vid.exists() and dst_nfo.is_file())

        # 将已恢复视频替换为同名、不同内容且不同大小的新视频
        vid.unlink()
        vid.write_bytes(b"BRAND-NEW-REPLACEMENT-VIDEO-DIFFERENT-SIZE-999999")

        svc = self._rebuild_service()
        r1 = svc.startup()
        r2 = svc.startup()
        self.assertEqual(r1["reconciled_undos"]["manual_review"], 1)
        self.assertEqual(r1["reconciled_undos"]["reverted"], 0)
        self.assertEqual(r2["reconciled_undos"]["reverted"], 0)
        self.assertTrue(vid.is_file())
        self.assertEqual(vid.read_bytes(), b"BRAND-NEW-REPLACEMENT-VIDEO-DIFFERENT-SIZE-999999")
        self.assertFalse(dst_vid.exists())
        self.assertTrue(dst_nfo.is_file())
        self.assertEqual(svc.get_undo_logs()["statuses"][log_name]["status"], "needs_review")

    def test_p0_undo_crash_nfo_first_replaced_nfo_frozen(self) -> None:
        vid = self._touch(self.downloads / "TGChan" / "existing_nfo_crash.mp4", b"vid-orig")
        nfo = self._touch(self.downloads / "TGChan" / "existing_nfo_crash.nfo", b"<orig/>")
        organizer.build_plan(self.org_cfg)
        exec_res = organizer.execute_plan(self.org_cfg)
        self.assertTrue(exec_res["ok"])
        dst_vid = Path(exec_res["results"][0]["target"])
        dst_nfo = dst_vid.with_suffix(".nfo")
        log_name = Path(exec_res["results"][0]["backup"]).name

        self._run_crash_subproc(
            """
            real_move = transfer.move_exclusive
            def _crash_move(*args, **kwargs):
                res = real_move(*args, **kwargs)
                os._exit(99)
                return res
            transfer.move_exclusive = _crash_move
            svc.run_undo_log(os.environ["LOG_NAME"])
            """,
            {"LOG_NAME": log_name},
        )
        # 确保是 NFO 先移出（逆序回滚）
        self.assertTrue(nfo.is_file() and not dst_nfo.exists() and dst_vid.is_file())

        nfo.unlink()
        nfo.write_bytes(b"<REPLACED-NEW-NFO-LONGER/>")

        svc = self._rebuild_service()
        r1 = svc.startup()
        svc.startup()
        self.assertEqual(r1["reconciled_undos"]["manual_review"], 1)
        self.assertEqual(nfo.read_bytes(), b"<REPLACED-NEW-NFO-LONGER/>")
        self.assertFalse(dst_nfo.exists())
        self.assertTrue(dst_vid.is_file())
        self.assertEqual(svc.get_undo_logs()["statuses"][log_name]["status"], "needs_review")

    def test_p0_undo_crash_unswapped_reverts_and_missing_identity_freezes(self) -> None:
        # 场景 A：无替换正常中断 -> 自动撤回，重试完整恢复
        vid = self._touch(self.downloads / "TGChan" / "clean_crash.mp4", b"clean-vid")
        nfo = self._touch(self.downloads / "TGChan" / "clean_crash.nfo", b"<clean/>")
        organizer.build_plan(self.org_cfg)
        exec_res = organizer.execute_plan(self.org_cfg)
        self.assertTrue(exec_res["ok"])
        dst_vid = Path(exec_res["results"][0]["target"])
        dst_nfo = dst_vid.with_suffix(".nfo")
        log_name = Path(exec_res["results"][0]["backup"]).name

        self._run_crash_subproc(
            """
            real_move = transfer.move_exclusive
            def _crash_move(*args, **kwargs):
                res = real_move(*args, **kwargs)
                os._exit(99)
                return res
            transfer.move_exclusive = _crash_move
            svc.run_undo_log(os.environ["LOG_NAME"])
            """,
            {"LOG_NAME": log_name},
        )
        svc = self._rebuild_service()
        r1 = svc.startup()
        r2 = svc.startup()
        self.assertEqual(r1["reconciled_undos"]["reverted"], 1)
        self.assertEqual(r2["reconciled_undos"]["reverted"], 0)
        self.assertTrue(dst_vid.is_file() and dst_nfo.is_file())
        self.assertEqual(svc.get_undo_logs()["statuses"][log_name]["status"], "ready")
        u_res = svc.run_undo_log(log_name)
        self.assertEqual((u_res["restored"], u_res["failed"], u_res["status"]), (2, 0, "completed"))
        self.assertTrue(vid.is_file() and nfo.is_file())

        # 场景 B：undo_journal 缺失身份字段 -> 严禁自动移动，直接冻结待人工核对
        fake_dst = self._touch(self.downloads / "TGChan" / "no_id.mp4", b"maybe-new")
        fake_src = self.library / "02_素人_社媒" / "tg" / "TGChan" / "no_id.mp4"
        fake_log = self.data_dir / "undo_log_noid.csv"
        fake_log.write_text("current_path,original_path\n", encoding="utf-8-sig")
        svc.task_store.record_undo_group_plan(
            fake_log.name,
            "g-0",
            [{"row_key": "0", "src_cur": str(fake_src), "dst_orig": str(fake_dst), "is_video": True}],
        )
        svc.task_store.update_undo_item_stage(fake_log.name, "g-0", 0, "moved")
        r3 = svc.startup()
        self.assertEqual(r3["reconciled_undos"]["manual_review"], 1)
        self.assertTrue(fake_dst.is_file())
        self.assertFalse(fake_src.exists())

    def test_p0_cross_volume_undo_uses_dst_identity(self) -> None:
        # 模拟跨卷复制：src_* 与 dst_* 的 dev/ino 不同，校验必须优先采用 dst_*
        dst_file = self._touch(self.downloads / "TGChan" / "xvol.mp4", b"xvol-data")
        src_cur = self.library / "02_素人_社媒" / "tg" / "TGChan" / "xvol.mp4"
        st = dst_file.stat(follow_symlinks=False)
        log = self.data_dir / "undo_log_xvol.csv"
        with log.open("w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["current_path", "original_path", "dst_dev", "dst_ino", "dst_size", "dst_mtime_ns"])
            w.writerow([str(src_cur), str(dst_file), "999", "888", str(st.st_size), str(st.st_mtime_ns)])
        self.svc.task_store.record_undo_group_plan(
            log.name,
            "g-0",
            [
                {
                    "row_key": "0",
                    "src_cur": str(src_cur),
                    "dst_orig": str(dst_file),
                    "src_dev": "999",
                    "src_ino": "888",
                    "src_size": int(st.st_size),
                    "src_mtime_ns": int(st.st_mtime_ns),
                    "is_video": True,
                }
            ],
        )
        self.svc.task_store.update_undo_item_stage(
            log.name,
            "g-0",
            0,
            "moved",
            dst_dev=str(st.st_dev),
            dst_ino=str(st.st_ino),
            dst_size=int(st.st_size),
            dst_mtime_ns=int(st.st_mtime_ns),
        )
        res = self.svc.startup()
        self.assertEqual(res["reconciled_undos"]["completed"], 1)
        self.assertEqual(self.svc.get_undo_logs()["statuses"][log.name]["status"], "completed")

    # --- P1 #2: CSV 部分写入失败禁止不完整回滚 ---

    def test_p1_partial_csv_write_blocks_rollback_until_startup_repairs(self) -> None:
        vid = self._touch(self.downloads / "TGChan" / "half_csv.mp4", b"half-vid")
        nfo = self._touch(self.downloads / "TGChan" / "half_csv.nfo", b"<half/>")
        organizer.build_plan(self.org_cfg)

        calls = {"n": 0}

        def _fail_second_csv(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("模拟磁盘已满")
            return append_undo_row_dedup(*args, **kwargs)

        with mock.patch("module.peach.transfer.append_undo_row_dedup", side_effect=_fail_second_csv):
            exec_res = organizer.execute_plan(self.org_cfg)

        self.assertFalse(exec_res["ok"])
        self.assertEqual(exec_res["results"][0]["status"], "failed")
        dst_vid = Path(exec_res["results"][0]["target"])
        dst_nfo = dst_vid.with_suffix(".nfo")
        log_path = Path(exec_res["results"][0]["backup"])
        self.assertTrue(dst_vid.is_file() and dst_nfo.is_file())
        self.assertEqual(self.svc.get_undo_logs()["statuses"][log_path.name]["status"], "needs_review")

        # 立即回滚必须被拒绝，视频和 NFO 都留在媒体库不分离
        blocked = self.svc.run_undo_log(log_path.name)
        self.assertEqual(blocked["restored"], 0)
        self.assertEqual(blocked["failed"], 1)
        self.assertTrue(dst_vid.is_file() and dst_nfo.is_file())

        # 重建服务并连续启动两次：补齐 CSV 且批次变为 ready（不能卡在 needs_review 或 already_undone）
        _UNDO_DEDUP_CACHE.clear()
        svc = self._rebuild_service()
        r1 = svc.startup()
        r2 = svc.startup()
        self.assertGreaterEqual(r1["reconciled"]["committed"], 1)
        self.assertEqual(r2["reconciled"]["committed"], 0)
        with log_path.open("r", newline="", encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 2)
        self.assertEqual(svc.get_undo_logs()["statuses"][log_path.name]["status"], "ready")

        undo_res = svc.run_undo_log(log_path.name)
        self.assertEqual(undo_res["restored"], 2)
        self.assertEqual(undo_res["failed"], 0)
        self.assertEqual(undo_res["status"], "completed")
        self.assertTrue(vid.is_file() and nfo.is_file())

    # --- P1 #3: 正向整理中断整组恢复（覆盖直通整理、外部源整理、归档复核） ---

    def test_p1_forward_crash_mid_group_direct_organizer_reverts_group(self) -> None:
        vid = self._touch(self.downloads / "TGChan" / "fwd_direct.mp4", b"fwd-direct-vid")
        nfo = self._touch(self.downloads / "TGChan" / "fwd_direct.nfo", b"<fwd/>")
        organizer.build_plan(self.org_cfg)
        plan_file = self.org_cfg.plan_file
        rules_file = self.org_cfg.rules_file
        meta_file = self.org_cfg.meta_file

        self._run_crash_subproc(
            """
            org_cfg = organizer.OrganizeConfig()
            org_cfg.enable = True
            org_cfg.sync_root = os.environ["ASMR_ROOT"]
            org_cfg.download_root = os.environ["DOWNLOADS"]
            org_cfg.backup_dir = ".organize_backup"
            org_cfg.plan_file = os.environ["PLAN_FILE"]
            org_cfg.meta_file = os.environ["META_FILE"]
            org_cfg.rules_file = os.environ["RULES_FILE"]
            org_cfg.scan_download_root = True
            org_cfg.scan_library_roots = True
            org_cfg.auto_learn_aliases = False
            org_cfg.media_rules.append(organizer.normalize_media_rule({
                "id": "peach_tg", "name": "Peach TG", "kind": "video",
                "layout": "peach_vault", "channels": ["TGChan"],
                "target_root": os.environ["LIBRARY"], "peach_source_tag": "tg",
                "peach_clean_names": True, "peach_include_images": True, "peach_by_author": True,
            }))
            history_store.configure(os.environ["HIST_DB"])
            organizer.configure(org_cfg)
            organizer.build_plan(org_cfg)
            real_move = transfer.move_exclusive
            def _crash_after_first(*args, **kwargs):
                res = real_move(*args, **kwargs)
                os._exit(99)
                return res
            organizer.move_exclusive = _crash_after_first
            transfer.move_exclusive = _crash_after_first
            organizer.execute_plan(org_cfg)
            """,
            {
                "ASMR_ROOT": str(self.asmr_root),
                "DOWNLOADS": str(self.downloads),
                "LIBRARY": str(self.library),
                "PLAN_FILE": str(plan_file),
                "META_FILE": str(meta_file),
                "RULES_FILE": str(rules_file),
                "HIST_DB": str(self.root / "history.db"),
            },
        )
        dst_vid = self.library / "02_素人_社媒" / "tg" / "TGChan" / "fwd_direct.mp4"
        self.assertTrue(dst_vid.is_file() and nfo.is_file() and not vid.exists())

        svc = self._rebuild_service()
        r1 = svc.startup()
        r2 = svc.startup()
        self.assertEqual(r1["reconciled"]["reverted"], 1)
        self.assertEqual(r2["reconciled"]["reverted"], 0)
        self.assertTrue(vid.is_file() and nfo.is_file())
        self.assertFalse(dst_vid.exists())

    def test_p1_forward_crash_mid_group_execute_plans_and_review_codes(self) -> None:
        # 外部源整理（execute_plans）
        vid = self._touch(self.downloads / "ext_grp.mp4", b"ext-vid")
        nfo = self._touch(self.downloads / "ext_grp.nfo", b"<ext/>")
        dst_vid = self.library / "02_素人_社媒" / "ext_grp.mp4"
        dst_nfo = self.library / "02_素人_社媒" / "ext_grp.nfo"
        undo_ext = self.data_dir / "undo_log_ext_crash.csv"
        st_v = vid.stat(follow_symlinks=False)
        st_n = nfo.stat(follow_symlinks=False)

        self._run_crash_subproc(
            """
            from pathlib import Path
            plans = [
                transfer.MovePlan(Path(os.environ["V_SRC"]), Path(os.environ["V_DST"]), "02_素人_社媒", "ext", size=int(os.environ["V_SZ"]), mtime_ns=int(os.environ["V_MT"]), video_group=os.environ["V_SRC"]),
                transfer.MovePlan(Path(os.environ["N_SRC"]), Path(os.environ["N_DST"]), "02_素人_社媒", "配套", size=int(os.environ["N_SZ"]), mtime_ns=int(os.environ["N_MT"]), video_group=os.environ["V_SRC"]),
            ]
            real_move = transfer.move_exclusive
            def _crash(*args, **kwargs):
                res = real_move(*args, **kwargs)
                os._exit(99)
                return res
            transfer.move_exclusive = _crash
            transfer.execute_plans(plans, Path(os.environ["UNDO"]), cleanup_empty_subdirs=False, task_store=svc.task_store)
            """,
            {
                "V_SRC": str(vid), "V_DST": str(dst_vid), "V_SZ": str(st_v.st_size), "V_MT": str(st_v.st_mtime_ns),
                "N_SRC": str(nfo), "N_DST": str(dst_nfo), "N_SZ": str(st_n.st_size), "N_MT": str(st_n.st_mtime_ns),
                "UNDO": str(undo_ext),
            },
        )
        self.assertTrue(dst_vid.is_file() and nfo.is_file() and not vid.exists())
        svc = self._rebuild_service()
        r1 = svc.startup()
        svc.startup()
        self.assertEqual(r1["reconciled"]["reverted"], 1)
        self.assertTrue(vid.is_file() and nfo.is_file() and not dst_vid.exists())

        # 归档复核（undo_log_codes_*.csv）
        cv = self._touch(self.library / "04_待整理_Inbox" / "SSIS-777.mp4", b"code-vid")
        cn = self._touch(self.library / "04_待整理_Inbox" / "SSIS-777.nfo", b"<code/>")
        cdv = self.library / "01_可刮削影视" / "SSIS-777.mp4"
        cdn = self.library / "01_可刮削影视" / "SSIS-777.nfo"
        undo_code = self.data_dir / "undo_log_codes_crash.csv"
        st_cv = cv.stat(follow_symlinks=False)
        st_cn = cn.stat(follow_symlinks=False)
        self._run_crash_subproc(
            """
            from pathlib import Path
            plans = [
                transfer.MovePlan(Path(os.environ["V_SRC"]), Path(os.environ["V_DST"]), "01_可刮削影视", "番号", detected_code="SSIS-777", size=int(os.environ["V_SZ"]), mtime_ns=int(os.environ["V_MT"]), video_group=os.environ["V_SRC"]),
                transfer.MovePlan(Path(os.environ["N_SRC"]), Path(os.environ["N_DST"]), "01_可刮削影视", "随影片", size=int(os.environ["N_SZ"]), mtime_ns=int(os.environ["N_MT"]), video_group=os.environ["V_SRC"]),
            ]
            real_move = transfer.move_exclusive
            def _crash(*args, **kwargs):
                res = real_move(*args, **kwargs)
                os._exit(99)
                return res
            transfer.move_exclusive = _crash
            transfer.execute_plans(plans, Path(os.environ["UNDO"]), cleanup_empty_subdirs=False, task_store=svc.task_store)
            """,
            {
                "V_SRC": str(cv), "V_DST": str(cdv), "V_SZ": str(st_cv.st_size), "V_MT": str(st_cv.st_mtime_ns),
                "N_SRC": str(cn), "N_DST": str(cdn), "N_SZ": str(st_cn.st_size), "N_MT": str(st_cn.st_mtime_ns),
                "UNDO": str(undo_code),
            },
        )
        self.assertTrue(cdv.is_file() and cn.is_file() and not cv.exists())
        svc = self._rebuild_service()
        r2 = svc.startup()
        svc.startup()
        self.assertEqual(r2["reconciled"]["reverted"], 1)
        self.assertTrue(cv.is_file() and cn.is_file() and not cdv.exists())

    # --- P1 #4: SQLite 权威批次状态，提交后崩溃不卡 waiting_retry + 多组中断 ---

    def test_p1_undo_db_commit_then_exit_recovers_as_completed(self) -> None:
        vid = self._touch(self.downloads / "TGChan" / "commit_crash.mp4", b"commit-vid")
        nfo = self._touch(self.downloads / "TGChan" / "commit_crash.nfo", b"<commit/>")
        organizer.build_plan(self.org_cfg)
        exec_res = organizer.execute_plan(self.org_cfg)
        self.assertTrue(exec_res["ok"])
        log_path = Path(exec_res["results"][0]["backup"])
        log_name = log_path.name

        self._run_crash_subproc(
            """
            real_fin = svc.task_store.finalize_undo_group
            def _crash_fin(*args, **kwargs):
                res = real_fin(*args, **kwargs)
                if len(args) >= 3 and args[2] == "committed":
                    os._exit(99)
                return res
            svc.task_store.finalize_undo_group = _crash_fin
            svc.run_undo_log(os.environ["LOG_NAME"])
            """,
            {"LOG_NAME": log_name},
        )
        # 删除缓存 JSON，证明恢复完全以 SQLite 为权威来源
        state_json = log_path.with_name(f"{log_name}.state.json")
        state_json.unlink(missing_ok=True)
        self.assertTrue(vid.is_file() and nfo.is_file())

        svc = self._rebuild_service()
        svc.startup()
        svc.startup()
        self.assertEqual(svc.get_undo_logs()["statuses"][log_name]["status"], "completed")
        retry = svc.run_undo_log(log_name)
        self.assertTrue(retry.get("already_undone"))
        self.assertEqual(retry["restored"], 0)
        self.assertEqual(retry["failed"], 1)

    def test_p1_multi_group_batch_group1_committed_group2_crashes(self) -> None:
        v1 = self._touch(self.downloads / "TGChan" / "g1.mp4", b"g1-vid")
        n1 = self._touch(self.downloads / "TGChan" / "g1.nfo", b"<g1/>")
        v2 = self._touch(self.downloads / "TGChan" / "g2.mp4", b"g2-vid")
        n2 = self._touch(self.downloads / "TGChan" / "g2.nfo", b"<g2/>")
        organizer.build_plan(self.org_cfg)
        exec_res = organizer.execute_plan(self.org_cfg)
        self.assertTrue(exec_res["ok"])
        log_name = Path(exec_res["results"][0]["backup"]).name

        # 第 1 组(2个文件)回滚完成后，在第 2 组移动第 1 个文件后强杀
        self._run_crash_subproc(
            """
            real_move = transfer.move_exclusive
            count = {"n": 0}
            def _crash_on_third(*args, **kwargs):
                res = real_move(*args, **kwargs)
                count["n"] += 1
                if count["n"] == 3:
                    os._exit(99)
                return res
            transfer.move_exclusive = _crash_on_third
            svc.run_undo_log(os.environ["LOG_NAME"])
            """,
            {"LOG_NAME": log_name},
        )
        svc = self._rebuild_service()
        r1 = svc.startup()
        svc.startup()
        self.assertEqual(r1["reconciled_undos"]["reverted"], 1)
        self.assertEqual(svc.get_undo_logs()["statuses"][log_name]["status"], "ready")

        # 确认第 1 组已恢复保持不变，第 2 组撤回库内后重试只恢复第 2 组
        done_pairs = [(v1, n1), (v2, n2)]
        restored_groups = [p for p in done_pairs if p[0].is_file() and p[1].is_file()]
        pending_groups = [p for p in done_pairs if not p[0].exists() and not p[1].exists()]
        self.assertEqual(len(restored_groups), 1)
        self.assertEqual(len(pending_groups), 1)

        retry = svc.run_undo_log(log_name)
        self.assertEqual((retry["restored"], retry["failed"], retry["status"]), (2, 0, "completed"))
        self.assertTrue(v1.is_file() and n1.is_file() and v2.is_file() and n2.is_file())

    # --- P1 #5: archive_metadata 提交失败必须明确报错并阻止错误复核 ---

    def test_p1_metadata_commit_failure_reports_failed_and_blocks_review(self) -> None:
        vid = self._touch(self.downloads / "TGChan" / "clip.mp4", b"clip-ssis")
        organizer.enqueue_downloaded_file(str(vid), "TGChan", caption="SSIS-123")
        with closing(self.svc.task_store._connect()) as conn, conn:
            conn.execute(
                """
                CREATE TRIGGER fail_meta_insert
                BEFORE INSERT ON archive_metadata
                BEGIN
                    SELECT RAISE(ABORT, 'simulated metadata write error');
                END;
                """
            )
        organizer.build_plan(self.org_cfg)
        exec_res = organizer.execute_plan(self.org_cfg)
        self.assertFalse(exec_res["ok"])
        self.assertEqual(exec_res["results"][0]["status"], "failed")
        self.assertIn("分类元数据", exec_res["results"][0]["message"])
        dst_vid = Path(exec_res["results"][0]["target"])
        log_name = Path(exec_res["results"][0]["backup"]).name
        self.assertTrue(dst_vid.is_file() and not vid.exists())
        self.assertEqual(self.svc.task_store.list_archive_metadata(), {})
        self.assertEqual(self.svc.get_undo_logs()["statuses"][log_name]["status"], "needs_review")

        # 立即复核必须输出 REVIEW，绝不能建议调到 04_待整理_Inbox
        plans = review_archived_codes(
            self.data_dir, self.downloads, self.library, ScanProgress(), task_store=self.svc.task_store
        )
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0].status, "REVIEW")
        self.assertTrue(plans[0].review)

        # 解除故障并重启两次：自动恢复元数据，复核不再报错或挪动分类
        with closing(self.svc.task_store._connect()) as conn, conn:
            conn.execute("DROP TRIGGER fail_meta_insert")
        svc = self._rebuild_service()
        r1 = svc.startup()
        svc.startup()
        self.assertEqual(r1["reconciled"]["committed"], 1)
        meta = svc.task_store.list_archive_metadata()
        self.assertEqual(len(meta), 1)
        self.assertEqual(next(iter(meta.values()))["extra_hint"], "SSIS-123")
        self.assertEqual(svc.get_undo_logs()["statuses"][log_name]["status"], "ready")
        after_plans = review_archived_codes(
            self.data_dir, self.downloads, self.library, ScanProgress(), task_store=svc.task_store
        )
        self.assertEqual(after_plans, [])

    # --- P1 #6: 根目录被空目录替换时拒绝写入；子目录不误判 ---

    def test_p1_replaced_root_dir_blocks_undo_and_nested_root_uses_longest_match(self) -> None:
        metube = self.downloads / "metube"
        metube.mkdir(parents=True)
        self.svc.config.rollback_roots = [str(self.downloads), str(metube)]
        self.org_cfg.extra_scan_dirs = [str(metube)]
        self.org_cfg.media_rules.append(
            organizer.normalize_media_rule(
                {
                    "id": "peach_metube",
                    "name": "Peach MeTube",
                    "kind": "video",
                    "layout": "peach_vault",
                    "channels": ["metube"],
                    "target_root": str(self.library),
                    "peach_source_tag": "yt",
                    "peach_clean_names": True,
                }
            )
        )
        vid = self._touch(self.downloads / "TGChan" / "mount_swap.mp4", b"mount-vid")
        mv = self._touch(metube / "mt_vid.mp4", b"mt-vid")
        organizer.build_plan(self.org_cfg)
        exec_res = organizer.execute_plan(self.org_cfg)
        self.assertTrue(exec_res["ok"])
        log_name = Path(exec_res["results"][0]["backup"]).name
        self.assertIsNotNone(self.svc.task_store.get_root_identity(str(self.downloads)))
        self.assertIsNotNone(self.svc.task_store.get_root_identity(str(metube)))

        # 替换 downloads 为空目录：回滚必须 waiting_retry，不能写入新空目录
        saved_downloads = self.root / "downloads_saved"
        os.replace(self.downloads, saved_downloads)
        self.downloads.mkdir()
        try:
            u_blocked = self.svc.run_undo_log(log_name)
            self.assertEqual(u_blocked["restored"], 0)
            self.assertEqual(u_blocked["failed"], 0)
            self.assertEqual(u_blocked["status"], "waiting_retry")
            self.assertFalse((self.downloads / "TGChan" / "mount_swap.mp4").exists())
        finally:
            self.downloads.rmdir()
            os.replace(saved_downloads, self.downloads)

        # 普通子目录 TGChan 重建（父根 downloads 身份不变）不应被误判为独立掉盘
        tg_dir = self.downloads / "TGChan"
        if tg_dir.exists():
            tg_dir.rmdir()
        tg_dir.mkdir()
        u_ok = self.svc.run_undo_log(log_name)
        self.assertEqual(u_ok["restored"], 2)
        self.assertEqual(u_ok["status"], "completed")
        self.assertTrue(vid.is_file() and mv.is_file())


if __name__ == "__main__":
    unittest.main()
