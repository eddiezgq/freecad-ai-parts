"""细则-F24 第四节门槛（原型）：RJ-201 + 轮毂带摩擦接触。只在 bench-fea 点名跑，结果打印在日志里"""
import glob
import os
import shutil
import sys
import time

import numpy as np

from tests.test_fea_bench import _faces, _plane, _write
from tools.proto_contact_fast import Fast, frd, read

RJ = "examples/apps/out/cobot_joint/RJ-201.step"


def _study(tmp, size):
    hub = _write(tmp / "hub.step", lambda o: o.cut([(3, o.addCylinder(0, 0, 68, 0, 0, 16, 35))], [(3, o.addCylinder(0, 0, 68, 0, 0, 16, 21.375))]))
    fr, fh = _faces(RJ), _faces(hub)

    def cyl(f, r):
        return [k["id"] for k in f if k["kind"] == "cylinder" and abs(k["radius_mm"] - r) < 1e-3]
    return {"format": "fea-study/1", "name": "hub",
            "bodies": [{"id": "shaft", "step_path": RJ, "material": "45-QT"}, {"id": "hub", "step_path": hub, "material": "45-QT"}],
            "supports": [{"type": "fixed", "body": "shaft", "faces": [_plane(fr, 2, 0)]}],
            "loads": [{"type": "force", "body": "hub", "faces": cyl(fh, 35), "vector_n": [-10000, 0, 0]}],
            "connections": [{"type": "contact", "id": "c1", "a": {"body": "hub", "faces": cyl(fh, 21.375)},
                             "b": {"body": "shaft", "faces": cyl(fr, 21.375)}, "friction_coefficient": 0.15}],
            "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": size}, "checks": {"convergence": False}, "time_limit_s": 36000}


def _peak():
    if sys.platform != "win32":
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    import ctypes
    from ctypes import wintypes as w

    class C(ctypes.Structure):
        _fields_ = [("cb", w.DWORD), ("PageFaultCount", w.DWORD)] + [(k, ctypes.c_size_t) for k in (
            "PeakWorkingSetSize", "WorkingSetSize", "a", "b", "c", "d", "PagefileUsage", "PeakPagefileUsage")]
    c = C()
    c.cb = ctypes.sizeof(c)
    k = ctypes.windll.kernel32
    k.GetCurrentProcess.restype = w.HANDLE
    k.K32GetProcessMemoryInfo.argtypes = [w.HANDLE, ctypes.c_void_p, w.DWORD]
    assert k.K32GetProcessMemoryInfo(k.GetCurrentProcess(), ctypes.byref(c), c.cb)
    return c.PeakWorkingSetSize / 2**20


def _fast(deck):
    s = Fast(read(deck), lambda m: print(m, flush=True))
    s.run()
    return s, s.mises()[1]


def test_small_mesh_agrees_with_calculix(tmp_path):
    from analysis.fea import run_study

    t = time.time()
    r = run_study(_study(tmp_path, 5.0), keep_dir=str(tmp_path / "k"))
    assert r["status"] == "ok", r["messages"]
    from analysis.common.solvers import ccx_version, find_ccx
    print("CalculiX 秒", round(time.time() - t), find_ccx(), ccx_version(find_ccx()), {i["name"]: i["verdict"] for i in r["data"]["steps"][0]["trust"]["items"]})
    f = glob.glob(str(tmp_path / "k") + "/**/job.frd", recursive=True)[0]
    s, vm = _fast(f[:-3] + "inp")
    _p, o = frd(f)
    ids = s.D["ids"]
    x, y, z, a, b, c = np.array([o["STRESS"][i][:6] for i in ids]).T
    v = np.sqrt(.5 * ((x - y) ** 2 + (y - z) ** 2 + (z - x) ** 2) + 3 * (a * a + b * b + c * c))
    fx = s.D["fix"].reshape(-1, 3).any(1)
    rc, rf = np.array([o["FORC"][i][:3] for i in ids])[fx].sum(0), s.reac.reshape(-1, 3)[fx].sum(0)
    print("最大应力 CalculiX", v.max(), "快", vm.max(), "支承反力", rc, rf)
    assert abs(vm.max() / v.max() - 1) <= 0.02 and np.linalg.norm(rc - rf) <= 0.01 * np.linalg.norm(rc)


def test_300k_nodes_within_an_hour(tmp_path, monkeypatch):
    from analysis.fea import run_study, solve

    deck = tmp_path / "big.inp"

    def grab(path, *_a, **_k):
        shutil.copy(path, deck)
        raise ValueError("只要输入文件")
    monkeypatch.setattr(solve, "_verify_multi", grab)
    monkeypatch.setattr(solve, "available_mb", lambda: 1e6)
    r = run_study(_study(tmp_path, 1.75))
    assert deck.exists(), r["messages"]
    t = time.time()
    s, vm = _fast(str(deck))
    sec = time.time() - t
    print(f"节点 {s.n}，{sec:.0f} 秒，峰值内存 {_peak():.0f} MB，最大应力 {vm.max():.1f} MPa，核数 {os.cpu_count()}")
    assert s.n > 280000 and sec < 3600 and _peak() < 16000 and s.it < 39
