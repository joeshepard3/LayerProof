"""Copy exactly the files that belong in the public source repository into a new folder.

    python packaging/export_source.py <empty-or-new-folder> [--block word1,word2,...] [--allow text1,text2,...]

Only the files on the list below are copied, so working folders, build output and
anything private next to the source can never be swept in. Every copied text file is
then scanned for the blocked words (and for anything that looks like a private key);
the export fails if any is found.
"""
import argparse
import fnmatch
import os
import re
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

INCLUDE = [
    "LICENSE", "README.md", "CONTRIBUTING.md", ".gitignore", "LayerProof.bat", "lp_post.py",
    "layerproof/*.py",
    "packaging/LayerProof.spec", "packaging/launcher.py", "packaging/layerproof.ico",
    "packaging/install.ps1", "packaging/uninstall.ps1", "packaging/README-FIRST.txt",
    "packaging/export_source.py",
    "tests/*.py", "tests/sensitivity-results-*.md",
    "coupons/README.md", "coupons/*.py", "coupons/results-template.csv",
]
TEXT = (".py", ".md", ".txt", ".csv", ".ps1", ".bat", ".spec", ".gitignore", "LICENSE")
ALWAYS_BLOCK = [r"PRIVATE KEY", r"signing-key", r"LP1-[A-Z0-9]{4,}", r"[\w.+-]+@[\w-]+\.(com|net|org|io)"]
ALLOW_EMAIL = set()


def files():
    out = []
    for pat in INCLUDE:
        d = os.path.join(ROOT, os.path.dirname(pat))
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            rel = os.path.join(os.path.dirname(pat), name).replace("\\", "/").lstrip("/")
            if fnmatch.fnmatch(rel, pat) and os.path.isfile(os.path.join(ROOT, rel)):
                out.append(rel)
    return sorted(set(out))


def scan(path, words, allow=()):
    if not path.endswith(TEXT):
        return []
    text = open(path, encoding="utf-8", errors="replace").read()
    for x in allow:                     # exact public strings (e.g. the project's own repository URL)
        text = re.sub(re.escape(x), " ", text, flags=re.I)
    hits = []
    for w in words:
        if w and w.lower() in text.lower():
            hits.append(w)
    for pat in ALWAYS_BLOCK:
        for m in re.finditer(pat, text):
            if m.group(0) not in ALLOW_EMAIL and "example" not in m.group(0):
                hits.append(m.group(0))
    return hits


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("dest")
    p.add_argument("--block", default="", help="comma-separated words that must not appear (names, paths)")
    p.add_argument("--allow", default="", help="comma-separated exact strings exempt from --block (already public)")
    a = p.parse_args(argv)
    if os.path.exists(a.dest) and os.listdir(a.dest):
        sys.exit(f"{a.dest} is not empty")
    words = [w.strip() for w in a.block.split(",") if w.strip()]
    allow = [w.strip() for w in a.allow.split(",") if w.strip()]
    bad = {}
    copied = files()
    for rel in copied:
        dst = os.path.join(a.dest, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(ROOT, rel), dst)
        hits = [] if rel == "packaging/export_source.py" else scan(dst, words, allow)
        if hits:
            bad[rel] = sorted(set(hits))
    for rel in copied:
        print("  " + rel)
    print(f"{len(copied)} files copied to {a.dest}")
    if bad:
        for rel, hits in bad.items():
            print(f"BLOCKED  {rel}: {', '.join(hits)}")
        sys.exit("Export failed the scan. Fix these files and export again into a new folder.")
    print("Scan clean.")


if __name__ == "__main__":
    main()
