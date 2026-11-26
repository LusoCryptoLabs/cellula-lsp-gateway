#!/usr/bin/env python3
"""Runs every test_*.py in this directory, one process each, as `python3 test_<name>.py`.
Prints ok or FAIL for each file and exits 1 if any failed. Each test brings its own stand-ins
for the LSP and the chain and talks to nothing outside this machine.
Run: python3 run_tests.py   (needs `cryptography`: pip install cryptography)"""
import glob, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
failed = []
files = sorted(glob.glob(os.path.join(HERE, 'test_*.py')))
for path in files:
    name = os.path.basename(path)
    try:
        done = subprocess.run([sys.executable, name], cwd=HERE, capture_output=True, text=True, timeout=600)
        code, out = done.returncode, done.stdout + done.stderr
    except subprocess.TimeoutExpired:
        code, out = 'timeout', 'timed out after 600 s'
    print('ok  ' if code == 0 else 'FAIL', name, flush=True)
    if code != 0:
        failed.append(name)
        print(out[-2000:], flush=True)
print(f'{len(files) - len(failed)} of {len(files)} passed')
sys.exit(1 if failed else 0)
