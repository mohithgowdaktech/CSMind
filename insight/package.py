"""Build .build/insight.zip for Lambda (Python 3.12, Linux x86-64). Run: python -m insight.package"""
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from insight import config, models

ROOT = config.HERE.parent
LIMIT = 250 * 1024 ** 2  # Lambda's limit on the unpacked size
SKIP = {"bin", "tests", "__pycache__"}
# Never imported at run time: the hub client is only for Tokenizer.from_pretrained, and
# zstandard ships two backends but CPython uses backend_c. CI imports the finished archive.
UNUSED = ("hf_xet", "huggingface_hub", "zstandard/_cffi", "onnxruntime/transformers", "onnxruntime/quantization", "onnxruntime/tools",
          "sympy", "mpmath", "isympy", "coloredlogs", "humanfriendly")
SOURCES = ["app/**/*.py", "insight/*.py", "insight/models.sha256.json", "insight/models/**/*", "insight/web/dist/**/*"]


def build():
    if not (config.HERE / "web" / "dist" / "index.html").exists():
        sys.exit("Build the interface first: npm ci && npm run build in insight/web")
    models.download()
    output = ROOT / ".build" / "insight.zip"
    output.parent.mkdir(exist_ok=True)
    with TemporaryDirectory() as tmp:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--target", tmp, "--platform", "manylinux2014_x86_64",
                        "--platform", "manylinux_2_27_x86_64", "--platform", "manylinux_2_28_x86_64", "--platform", "manylinux_2_34_x86_64",
                        "--python-version", "3.12", "--implementation", "cp", "--only-binary=:all:", "--no-compile",
                        "-r", str(config.HERE / "requirements.txt")], check=True)
        with ZipFile(output, "w", ZIP_DEFLATED) as bundle:
            target = Path(tmp)
            for file in sorted(target.rglob("*")):
                parts = file.relative_to(target).parts
                if file.is_file() and not SKIP & set(parts) and not "/".join(parts).startswith(UNUSED):
                    bundle.write(file, file.relative_to(target))
            for pattern in SOURCES:
                for file in sorted(ROOT.glob(pattern)):
                    if file.is_file() and "__pycache__" not in file.parts:
                        bundle.write(file, file.relative_to(ROOT))
            size = sum(i.file_size for i in bundle.infolist())
    print(f"{output}: {output.stat().st_size / 1e6:.0f} MB zipped, {size / 1e6:.0f} MB unpacked")
    if size > LIMIT:
        sys.exit("Over Lambda's 250 MB unpacked limit")


if __name__ == "__main__":
    build()
