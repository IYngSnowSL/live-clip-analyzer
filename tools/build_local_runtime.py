"""后台构建 llama-cpp-python（CPU 版），用 mingw g++ + CMake。

本机没有 MSVC，所以显式指定 MinGW Makefiles 生成器与编译器路径。
产物只作为"本地文本运行时"的候选实现之一，不写进仓库。
"""
import os
import subprocess
import sys

MINGW = r"D:\Vscode_For_C\mingw64\bin"
env = dict(os.environ)
env["PATH"] = MINGW + os.pathsep + env.get("PATH", "")
env["CMAKE_GENERATOR"] = "MinGW Makefiles"
env["CMAKE_C_COMPILER"] = MINGW + r"\gcc.exe"
env["CMAKE_CXX_COMPILER"] = MINGW + r"\g++.exe"
env["CMAKE_MAKE_PROGRAM"] = MINGW + r"\mingw32-make.exe"
env["CMAKE_BUILD_PARALLEL_LEVEL"] = "8"

print("[build] pip install toolchain", flush=True)
subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "cmake", "ninja"],
               check=True)
print("[build] pip install llama-cpp-python (source build)", flush=True)
proc = subprocess.run(
    [sys.executable, "-m", "pip", "install", "--no-cache-dir",
     "--no-binary=:all:", "llama-cpp-python==0.3.36"],
    env=env,
)
print("[build] exit", proc.returncode, flush=True)
sys.exit(proc.returncode)
