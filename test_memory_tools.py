"""Memory mode tests. No tests invoke the privileged helper."""
import os
import unittest
from unittest.mock import Mock, patch
import monitor as m

mem = m.mem


class MemoryModeTests(unittest.TestCase):
    def test_identity_and_ranking(self):
        old = {(i,1): ("app.exe", 100) for i in range(1, 31)}
        new = {(i,1): ("app.exe", i*7) for i in range(1, 30)}
        new[30,2] = ("app.exe", 1)
        new[2,1] = ("new.exe", 20)
        report = mem.ranking(old, new)
        self.assertEqual(report["compared"], 28)
        self.assertEqual(len(report["decreased"]), 10)
        self.assertEqual(len(report["increased"]), 10)
        self.assertEqual([r["pid"] for r in report["decreased"]][:2], [1,3])
        self.assertEqual(report["increased"][0]["delta"], 103)

    def test_background_checks(self):
        procs = {}
        for pid, exe in enumerate(["chrome.exe","chrome.exe","python.exe","Code.exe","Rscript.exe",
                                  "matlab.exe","unknown.exe","msedge.exe","qq.exe","wechat.exe","spotify.exe"], 20):
            p = Mock(pid=pid)
            p.name.return_value = exe
            p.username.return_value = "me" if pid != 28 else "another"
            p.create_time.return_value = 100
            p.memory_info.return_value.rss = 1024
            procs[pid] = p
        with patch.object(mem.psutil,"pids",return_value=list(procs)), \
             patch.object(mem.psutil,"Process",side_effect=lambda pid=20: procs[pid]), \
             patch.object(mem,"_session",side_effect=lambda pid: int(pid==29)), \
             patch.object(mem,"_windows",return_value={21}), \
             patch.object(mem,"_cpu",side_effect=lambda p: next(times) if p.pid==27 else 0), \
             patch.object(mem.time,"sleep"):
            times = iter([1,1.25])
            results = mem.candidates()
            self.assertEqual([g["name"] for g in results], ["spotify.exe"])

    def test_revalidate_and_never_expand_members(self):
        group = dict(name="chrome.exe", members=[(1,10),(2,20)])
        fresh = dict(name="chrome.exe", members=[(1,10),(2,21),(3,30)])
        with patch.object(mem,"candidates",return_value=[fresh]), patch.object(mem,"_windows",return_value=set()) as wins, \
             patch.object(mem,"trim",return_value=True) as trim:
            self.assertEqual(mem.trim_selected([group]), [(1,10)])
            trim.assert_called_once_with(1,10,"chrome.exe")
            wins.return_value = {2}
            self.assertEqual(mem.trim_selected([group]), [])
            self.assertEqual(trim.call_count, 1)

    def test_light_clears_only_monitor_cache(self):
        cache = m.history.SearchCache()
        cache.entries["test"] = (0,100,None,None,False)
        cache.size = 100
        pid = os.getpid()
        job = m.MemoryOptimization()
        with patch.object(m,"search_cache",cache), patch.object(mem,"trim",return_value=True) as trim, \
             patch.object(mem,"snapshot",side_effect=[{(pid,1):("Monitor",300)},{(pid,1):("Monitor",150)}]), \
             patch.object(m.time,"sleep"), patch.object(job,"deep") as deep:
            job.run("light", [])
            deep.assert_not_called()
            self.assertEqual(trim.call_args.args[0], pid)
            self.assertEqual(cache.size, 0)
            self.assertFalse(cache.entries)
            self.assertEqual(job.status()["cacheBytes"],100)
            self.assertEqual(job.status()["decreased"][0]["delta"],-150)

    def test_expired_or_arbitrary_target_rejected(self):
        job = m.MemoryOptimization()
        group = dict(name="chrome.exe", size=99, members=[(1,99)])
        with patch.object(job,"supported",return_value=True), patch.object(mem,"candidates",return_value=[group]), \
             patch.object(m.time,"monotonic",return_value=1) as clock, patch.object(m.threading,"Thread") as thread:
            self.assertEqual(job.start("smart", ["a"*24]),410)
            token = job.choices()[0]["id"]
            clock.return_value=125
            self.assertEqual(job.start("smart",[token]),410)
            thread.assert_not_called()
            token = job.choices()[0]["id"]
            self.assertEqual(job.start("smart",[token]),202)
            self.assertEqual(thread.call_args.kwargs["args"],("smart",[group]))
            self.assertFalse(job.offers)

    def test_smart_skipped_and_partial_reports(self):
        job = m.MemoryOptimization()
        selected = [dict(name="chrome.exe", members=[(11,10),(22,20)])]
        with patch.object(mem,"snapshot",return_value={(11,10):("chrome.exe",20),(22,20):("chrome.exe",40)}), \
             patch.object(mem,"trim_selected",return_value=[]) as trim, patch.object(m.time,"sleep"), \
             patch.object(job,"deep") as deep:
            job.run("smart",selected)
            self.assertEqual(job.status()["state"],"skipped")
            trim.return_value=[(11,10)]
            job.run("smart",selected)
            self.assertEqual(job.status()["state"],"partial")
            self.assertEqual(job.status()["skipped"],1)
            self.assertEqual(job.status()["compared"],1)
            deep.assert_not_called()
