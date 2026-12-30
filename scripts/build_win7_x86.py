# -*- coding: utf-8 -*-
"""build_win7_x86.py —— Windows 7 32 位版一键构建流水线（Qt5 / PySide2 / Python 3.7 win32）
=====================================================================================
整条链路跑在 **32 位 Python 3.7** 上，输出独立目录 dist/win7_x86 与
build/PyInjector-win7-x86，不覆盖标准版产物。

为什么 Win7 只保留 32 位一条链（v2.2.15 起）：
  PyInstaller 的 exe 架构由解释器位数决定；32 位 exe 借助 WOW64 在 32/64 位 Win7
  及 Win10/11 上都能运行，一个产物覆盖全部 Win7 用户，省去 64 位独立构建链。

流程（任一步失败立即中止）：
  1) 解释器体检：必须 Python 3.7.x 且 32 位，PySide2 可导入
  2) 版本核对：APP_VERSION 与 build.py 共用同一来源
  3) 测试：tests/test_*.py（跳过硬依赖 PySide6 的用例）+ test_win7_build.py
  4) 文档 HTML：docs/使用方法.md -> docs/使用方法.html
  5) PyInstaller 打包：PyInjector-win7-x86.spec -> dist/win7_x86/TVBox源管家Win7x86.exe
  6) 部署冒烟：_local/dev/deploy_win7_x86.py（含 PE x86 架构校验）

用法：
  python scripts/build_win7_x86.py                # 完整流水线
  python scripts/build_win7_x86.py --skip-tests
"""
import os
import re
import struct
import subprocess
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))       # scripts/
ROOT = os.path.dirname(HERE)                             # 仓库根
SRC = os.path.join(ROOT, "src")
TESTS = os.path.join(ROOT, "tests")
INJ = os.path.join(SRC, "injector.py")
LOCAL = os.path.join(ROOT, "_local")
MD2HTML = os.path.join(LOCAL, "tools", "md2html.py")
DEPLOY = os.path.join(LOCAL, "dev", "deploy_win7_x86.py")
SPEC = "PyInjector-win7-x86.spec"
DISTPATH = os.path.join(ROOT, "dist", "win7_x86")
# PyInstaller 会在 workpath 下再建一个以 spec 名命名的子目录，
# 故传 build/ 即得到 build/PyInjector-win7-x86/（与标准版 build/PyInjector/ 隔离）
WORKPATH = os.path.join(ROOT, "build")


def sh(cmd, env=None):
    print("\n$ %s" % " ".join(cmd))
    e = dict(os.environ)
    if env:
        e.update(env)
    rc = subprocess.call(cmd, cwd=ROOT, env=e)
    if rc != 0:
        print("!! 命令失败 rc=%d：%s" % (rc, " ".join(cmd)))
        sys.exit(rc)
    return rc


def main():
    # ---- 1) 解释器体检：必须 Python 3.7 + 32 位 + PySide2 ----
    print("== 1) 解释器体检（Python 3.7 / 32-bit / PySide2）==")
    venv_py = os.path.join(os.path.expanduser("~"),
                           ".workbuddy/binaries/python/envs/win37_x86/Scripts/python.exe")
    VPY = venv_py if os.path.isfile(venv_py) else sys.executable
    print("使用解释器：%s" % VPY)
    info = subprocess.run([VPY, "-c",
                           "import sys, platform, struct; "
                           "sys.stdout.write(platform.python_version() + '|' + str(struct.calcsize('P') * 8))"],
                          capture_output=True, text=True)
    parts = info.stdout.strip().split("|")
    ver = parts[0] if parts else ""
    bits = parts[1] if len(parts) > 1 else "?"
    if not ver.startswith("3.7."):
        print("!! Win7 32 位版必须用 Python 3.7，当前是 %s —— "
              "请改用 envs/win37_x86（见 scripts/requirements-win7.txt）" % (ver or info.stderr[:120]))
        sys.exit(1)
    if bits != "32":
        print("!! 当前解释器是 %s 位，会打出 64 位 exe；请用 32 位 Python 3.7（envs/win37_x86）" % bits)
        sys.exit(1)
    chk = subprocess.run([VPY, "-c", "import PySide2; print(PySide2.__version__)"],
                         capture_output=True, text=True)
    if chk.returncode != 0:
        print("!! PySide2 不可用：%s" % chk.stderr.strip()[:200])
        sys.exit(1)
    print("✓ Python %s (32-bit) + PySide2 %s" % (ver, chk.stdout.strip()))

    # ---- 2) 版本核对 ----
    print("\n== 2) 版本核对 ==")
    m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', open(INJ, encoding="utf-8").read())
    if not m:
        print("!! injector.py 中找不到 APP_VERSION")
        sys.exit(1)
    ver = m.group(1)
    today6 = datetime.now().strftime("%y%m%d")
    if re.fullmatch(r"\d+\.\d+\.\d+", ver):
        print("✓ APP_VERSION=%s 为语义化三段式版本，无需日期核对" % ver)
    elif ver.isdigit() and len(ver) == 10:
        if ver[:6] != today6:
            print("!! APP_VERSION=%s 须为 YYMMDDHHMM 格式且日期须为今天（%s）" % (ver, today6))
            sys.exit(1)
        print("✓ APP_VERSION=%s 与今天 %s 一致" % (ver, today6))
    else:
        print("⚠️ APP_VERSION=%s 为非标准版本号，跳过日期核对" % ver)

    # ---- 3) 测试 ----
    if "--skip-tests" in sys.argv or not os.path.isdir(TESTS):
        print("\n== 3) 跳过测试 ==")
    else:
        print("\n== 3) 测试（纯逻辑用例 + Qt5 32 位 GUI 冒烟）==")
        env = {"QT_QPA_PLATFORM": "offscreen", "PYTHONIOENCODING": "utf-8",
               "PYTHONPATH": SRC + os.pathsep + ROOT}
        tests = []
        for f in sorted(os.listdir(TESTS)):
            if not (f.startswith("test_") and f.endswith(".py")):
                continue
            src = open(os.path.join(TESTS, f), encoding="utf-8", errors="replace").read()
            if "PySide6" in src:
                continue
            tests.append(f)
        failed = []
        for t in tests:
            print("--- %s" % t)
            log = os.path.join(os.environ.get("TEMP", "/tmp"), t + ".win7x86.log")
            with open(log, "w", encoding="utf-8", errors="replace") as lf:
                rc = subprocess.call([VPY, os.path.join("tests", t)], cwd=ROOT, stdout=lf,
                                     stderr=subprocess.STDOUT,
                                     env=dict(os.environ, **env))
            if rc != 0:
                failed.append(t)
        if failed:
            print("!! 失败：%s（日志见 %%TEMP%%/*.win7x86.log）" % " ".join(failed))
            sys.exit(1)
        print("✓ Win7 32 位版测试全部通过")

    # ---- 4) 文档 HTML ----
    if os.path.isfile(MD2HTML):
        print("\n== 4) 生成文档 HTML（docs/使用方法.html）==")
        sh([VPY, MD2HTML])
    else:
        print("\n== 4) 跳过 HTML 生成 ==")

    # ---- 5) 打包 ----
    print("\n== 5) PyInstaller 打包（Qt5 / 32-bit）==")
    sh([VPY, "-m", "PyInstaller", SPEC, "--noconfirm",
        "--distpath", DISTPATH, "--workpath", WORKPATH])

    # ---- 6) 部署 + 冒烟 ----
    if os.path.isfile(DEPLOY):
        print("\n== 6) 部署冒烟 ==")
        sh([VPY, DEPLOY])
    else:
        print("\n== 6) 跳过部署冒烟（exe 已在 %s 产出）==" % DISTPATH)
    print("\n✅ build_win7_x86.py 全流程完成：TVBox源管家_Win7 v%s" % ver)


if __name__ == "__main__":
    main()
