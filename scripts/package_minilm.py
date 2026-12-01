"""Build the standalone Linux x86-64 embedding Lambda archive."""
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlretrieve
from zipfile import ZIP_DEFLATED, ZipFile
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
BASE = f"https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/{REVISION}"


def build():
    output = ROOT / ".build"
    output.mkdir(exist_ok=True)
    with TemporaryDirectory() as tmp:
        target = Path(tmp)
        # Only inference dependencies are needed. Skip training, model conversion and hub clients.
        subprocess.run([sys.executable, "-m", "pip", "install", "--no-deps", "--no-compile",
                        "--only-binary=:all:", "--platform", "manylinux2014_x86_64",
                        "--platform", "manylinux_2_28_x86_64", "--python-version", "3.12",
                        "--implementation", "cp", "--target", tmp, "onnxruntime==1.20.1",
                        "numpy==1.26.4", "tokenizers==0.21.4", "packaging==24.2",
                        "flatbuffers==25.2.10"], check=True)
        assets = target / "minilm"
        assets.mkdir()
        for remote, local in [("onnx/model_quint8_avx2.onnx", "model.onnx"),
                              ("tokenizer.json", "tokenizer.json"), ("README.md", "MODEL_CARD.md")]:
            urlretrieve(f"{BASE}/{remote}", assets / local)
        urlretrieve("https://www.apache.org/licenses/LICENSE-2.0.txt", assets / "LICENSE")
        with ZipFile(output / "hybrid-minilm.zip", "w", ZIP_DEFLATED) as z:
            for f in target.rglob("*"):
                if f.is_file() and f.relative_to(target).parts[0] != "bin":
                    z.write(f, f.relative_to(target))
            z.write(ROOT / "lambdas/minilm.py", "lambdas/minilm.py")
            if sum(i.file_size for i in z.infolist()) > 250 * 1024**2:
                raise ValueError("MiniLM exceeds the Lambda uncompressed package limit")


if __name__ == "__main__":
    build()
